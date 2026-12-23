"""
18m-flume cart control panel (tkinter; works on Windows and Linux).

This file is only a thin wrapper: every button calls the same functions you can call from a
script (CameraCart18m, bedscan_18m.bedscan_procedure, SurfaceHeightScanner), e.g.

    from CameraCart18m import CameraCart18m
    with CameraCart18m() as cart:
        cart.jog_absolute(1000)

Run:  python cart_gui.py
"""
import math
import os
import queue
import sys
import threading
import time
import traceback

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog, ttk
except ImportError:
    sys.exit("tkinter is missing.\n  Linux:   sudo apt install python3-tk\n"
             "  Windows: re-run the Python installer and tick 'tcl/tk and IDLE'.")

try:
    import CameraCart18m as ccl
    import bedscan_18m as bs
    import surface_height_scan_18m as sh
    from acr_binary import ACRMotionBlocked
except ImportError as e:
    sys.exit(f"Missing dependency: {e}\nInstall with:  pip install -r requirements.txt")

POLL_S = 0.25            # position refresh period
STATUS_EVERY = 4         # read homed/moving/stopped flags every N position polls
LOG_MAX_LINES = 3000
NO_ESP32 = "None (cart only)"
CHOOSE = "choose…"


# --------------------------------------------------------------------------- helpers
class _LogWriter:
    """Replaces sys.stdout/stderr so print() output from the scripts shows up in the GUI log."""
    def __init__(self, q, original):
        self.q, self.original = q, original

    def write(self, text):
        if self.original:
            try:
                self.original.write(text)
            except Exception:
                pass
        if text:
            self.q.put(text)

    def flush(self):
        if self.original:
            try:
                self.original.flush()
            except Exception:
                pass


class FieldsDialog(tk.Toplevel):
    """Small modal form. fields = [(key, label, kind, default[, options])], kind: float|int|choice."""
    def __init__(self, parent, title, fields, intro="", ok_text="Start"):
        super().__init__(parent)
        self.title(title)
        self.transient(parent)
        self.resizable(False, False)
        self.result = None
        self.vars = {}
        frm = ttk.Frame(self, padding=12)
        frm.grid()
        row = 0
        if intro:
            ttk.Label(frm, text=intro, wraplength=340, justify="left").grid(
                row=row, column=0, columnspan=2, sticky="w", pady=(0, 8))
            row += 1
        first = None
        for f in fields:
            key, label, kind, default = f[:4]
            ttk.Label(frm, text=label).grid(row=row, column=0, sticky="w", pady=3)
            var = tk.StringVar(value=str(default))
            if kind == "choice":
                w = ttk.Combobox(frm, textvariable=var, values=f[4], state="readonly", width=18)
            else:
                w = ttk.Entry(frm, textvariable=var, width=20)
            w.grid(row=row, column=1, sticky="ew", padx=(10, 0))
            first = first or w
            self.vars[key] = (var, kind)
            row += 1
        btns = ttk.Frame(frm)
        btns.grid(row=row, column=0, columnspan=2, sticky="e", pady=(10, 0))
        ttk.Button(btns, text=ok_text, command=self._ok).pack(side="left", padx=4)
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="left")
        self.bind("<Return>", self._ok)
        self.bind("<Escape>", lambda e: self.destroy())
        self.grab_set()
        if first:
            first.focus_set()
        self.wait_window()

    def _ok(self, *_):
        out = {}
        try:
            for key, (var, kind) in self.vars.items():
                v = var.get()
                out[key] = float(v) if kind == "float" else int(float(v)) if kind == "int" else v
        except ValueError:
            messagebox.showerror("Invalid value", "Please enter numbers only.", parent=self)
            return
        if CHOOSE in out.values():
            messagebox.showerror("Choose an option", "Please choose an option from the list first.", parent=self)
            return
        self.result = out
        self.destroy()


def serial_ports():
    """Serial ports on this PC, with the default first."""
    try:
        from serial.tools import list_ports
        found = [p.device for p in list_ports.comports() if p.vid is not None]    # USB devices only
    except Exception:
        found = []
    return [ccl.ESP32_PORT] + [p for p in found if p != ccl.ESP32_PORT]


class ScanGraph(ttk.LabelFrame):
    """Last wet scan, last dry scan and their difference (water depth), on a plain canvas."""
    COLORS = {"wet": "#257de0", "dry": "#f47230", "depth": "#00b894"}
    NAMES = {"wet": "Wet surface", "dry": "Dry bed", "depth": "Water depth"}
    INK, MUTED, GRID = "#191919", "#666666", "#e4e4e4"
    LEFT, RIGHT, TOP, BOTTOM = 52, 92, 12, 36

    def __init__(self, parent):
        super().__init__(parent, text="Surface height scans", padding=6)
        self.scans = {"wet": None, "dry": None}
        self.depth = {}
        self.view = None
        self.columnconfigure((0, 1), weight=1, uniform="scan")
        self.rowconfigure(1, weight=1)
        self.file_lbls = {}
        for col, kind in enumerate(("wet", "dry")):
            f = ttk.Frame(self)
            f.grid(row=0, column=col, sticky="ew", padx=3)
            f.columnconfigure(1, weight=1)
            ttk.Button(f, text=f"Choose {kind} scan…", command=lambda k=kind: self.choose(k)).grid(row=0, column=0)
            self.file_lbls[kind] = ttk.Label(f, text="none yet", foreground=self.MUTED, width=10)
            self.file_lbls[kind].grid(row=0, column=1, sticky="ew", padx=6)
        self.canvas = tk.Canvas(self, height=190, background="white", highlightthickness=0)
        self.canvas.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=(6, 0))
        self.canvas.bind("<Configure>", lambda e: self.draw())
        self.canvas.bind("<Motion>", self._hover)
        self.canvas.bind("<Leave>", lambda e: self.canvas.delete("hover"))

    def choose(self, kind):
        path = filedialog.askopenfilename(parent=self, title=f"Choose the {kind} scan", initialdir=os.getcwd(),
                                          filetypes=[("Scan files", "*.csv"), ("All files", "*")])
        if path:
            self.load(kind, path)

    def load(self, kind, path):
        try:
            scan = sh.load_scan_csv(path)
        except (OSError, ValueError, UnicodeError) as e:
            messagebox.showerror("Could not open scan", str(e), parent=self)
            return
        name = os.path.basename(path)
        other = "dry" if kind == "wet" else "wet"
        if f"_scan_{other}_" in name:
            print(f"Note: {name} is labelled {other} but was chosen as the {kind} scan.")
        self.scans[kind] = scan
        self.file_lbls[kind].configure(text=name.replace("surface_height_scan_", "").replace(".csv", ""),
                                       foreground=self.INK)
        self.depth = sh.water_depth(self.scans["wet"], self.scans["dry"]) if all(self.scans.values()) else {}
        if all(self.scans.values()) and not self.depth:
            print("The wet and dry scans do not cover the same positions, so there is no depth to show.")
        self.draw()

    def series(self):
        return [(k, d) for k, d in (("wet", self.scans["wet"]), ("dry", self.scans["dry"]), ("depth", self.depth)) if d]

    @staticmethod
    def _step(span, count):
        raw = max(span, 1e-6) / count
        mag = 10 ** math.floor(math.log10(raw))
        return next(m * mag for m in (1, 2, 5, 10) if m * mag >= raw)

    def draw(self):
        c = self.canvas
        c.delete("all")
        self.view = None
        w, h = c.winfo_width(), c.winfo_height()
        series = self.series()
        if not series:
            c.create_text(w / 2, h / 2, fill=self.MUTED, justify="center",
                          text="Run a wet and a dry surface height scan, or choose saved ones, to see the water depth.")
            return
        points = [p for _, d in series for line in d.values() for p in line]
        xs, vs = [p[0] for p in points], [p[1] for p in points]
        xmin, xmax = min(xs), max(xs)
        if xmax - xmin < 1:
            xmin, xmax = xmin - 1, xmax + 1
        lo, hi = min(0, min(vs)), max(max(vs), 1)
        ystep = self._step(hi - lo, max(2, (h - self.TOP - self.BOTTOM) // 32))
        lo, hi = math.floor(lo / ystep) * ystep, math.ceil(hi / ystep) * ystep
        x0, x1, y0, y1 = self.LEFT, w - self.RIGHT, self.TOP, h - self.BOTTOM
        if x1 - x0 < 50 or y1 - y0 < 30:
            return

        # Upstream (large position) on the left, to match the track diagram above.
        def X(v): return x0 + (xmax - v) / (xmax - xmin) * (x1 - x0)
        def Y(v): return y1 - (v - lo) / (hi - lo) * (y1 - y0)
        small = ("TkDefaultFont", 8)
        for i in range(round((hi - lo) / ystep) + 1):
            v = lo + i * ystep
            c.create_line(x0, Y(v), x1, Y(v), fill="#a8a8a8" if abs(v) < 1e-9 else self.GRID)
            c.create_text(x0 - 6, Y(v), text=f"{v:g}", anchor="e", fill=self.MUTED, font=small)
        xstep = self._step(xmax - xmin, max(2, (x1 - x0) // 80))
        v = math.ceil(xmin / xstep) * xstep
        while v <= xmax:
            c.create_text(X(v), y1 + 9, text=f"{v:,.0f}", fill=self.MUTED, font=small)
            v += xstep
        c.create_text((x0 + x1) / 2, h - 9, fill=self.MUTED, font=small,
                      text="◀ upstream     cart position (mm)     downstream ▶")
        c.create_text(9, (y0 + y1) / 2, text="Height (mm)", angle=90, fill=self.MUTED, font=small)
        labels = []
        for kind, data in series:
            for line in data.values():
                xy = [n for x, v in line for n in (X(x), Y(v))]
                if len(line) > 1:
                    c.create_line(*xy, fill=self.COLORS[kind], width=1 if len(data) > 1 else 2,
                                  joinstyle="round")
                else:
                    c.create_oval(xy[0] - 4, xy[1] - 4, xy[0] + 4, xy[1] + 4, fill=self.COLORS[kind], outline="")
            labels.append([Y(min(data.values(), key=lambda d: d[0][0])[0][1]), kind])
        # Name each line at its right-hand end, nudged apart so the names never overlap.
        labels.sort()
        for i, item in enumerate(labels):
            item[0] = max(item[0], y0 + 4, labels[i - 1][0] + 15 if i else 0)
        overflow = labels[-1][0] - y1
        for item in labels:
            y = item[0] - max(0, overflow)
            c.create_line(x1 + 6, y, x1 + 16, y, fill=self.COLORS[item[1]], width=3)
            c.create_text(x1 + 20, y, text=self.NAMES[item[1]], anchor="w", fill=self.INK, font=small)
        self.view = (x0, x1, y0, y1, xmin, xmax, Y)

    def _hover(self, event):
        c = self.canvas
        c.delete("hover")
        if not self.view:
            return
        x0, x1, y0, y1, xmin, xmax, Y = self.view
        if not x0 <= event.x <= x1:
            return
        pos = xmax - (event.x - x0) / (x1 - x0) * (xmax - xmin)
        lines = [f"{pos:,.0f} mm"]
        c.create_line(event.x, y0, event.x, y1, fill="#8a8a8a", tags="hover")
        for kind, data in self.series():
            values = [v for line in data.values() if (v := sh.interpolate(line, pos)) is not None]
            if not values:
                continue
            v = sum(values) / len(values)
            c.create_oval(event.x - 4, Y(v) - 4, event.x + 4, Y(v) + 4, fill=self.COLORS[kind],
                          outline="white", width=2, tags="hover")
            lines.append(f"{self.NAMES[kind]}: {v:.1f} mm{f' (mean of {len(values)})' if len(values) > 1 else ''}")
        left = event.x > (x0 + x1) / 2
        t = c.create_text(event.x + (-14 if left else 14), y0 + 6, anchor="ne" if left else "nw", fill=self.INK,
                          text="\n".join(lines), font=("TkDefaultFont", 9), tags="hover")
        bx0, by0, bx1, by1 = c.bbox(t)
        c.create_rectangle(bx0 - 5, by0 - 3, bx1 + 5, by1 + 3, fill="white", outline="#c8c8c8", tags="hover")
        c.tag_raise(t)


# --------------------------------------------------------------------------- app
class CartApp:
    def __init__(self, root):
        self.root = root
        root.title("18m Flume Camera Cart")
        root.minsize(780, 700)
        root.geometry(f"900x{max(700, min(1000, root.winfo_screenheight() - 100))}")

        self.cart = None
        self.scanner = None
        self.busy = False
        self.cancel = threading.Event()
        self._closing = False
        self.pos_mm = None
        self.last_jog = 100.0
        self.log_q = queue.Queue()
        self.ui_q = queue.Queue()
        self.motion_btns, self.esp_btns = [], []

        self._build()
        sys.stdout = _LogWriter(self.log_q, sys.__stdout__)
        sys.stderr = _LogWriter(self.log_q, sys.__stderr__)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._update_buttons()
        self._draw_track()
        root.after(100, self._drain)

    # ---- layout ---------------------------------------------------------------
    def _build(self):
        r = self.root
        r.columnconfigure(0, weight=1)
        r.rowconfigure(4, weight=1)

        # connection
        c = ttk.LabelFrame(r, text="Connection", padding=8)
        c.grid(row=0, column=0, sticky="ew", padx=10, pady=(10, 4))
        self.ip_var = tk.StringVar(value=ccl.CART_IP)
        self.esp_var = tk.StringVar(value=ccl.ESP32_PORT)
        ttk.Label(c, text="Cart IP").grid(row=0, column=0)
        ttk.Entry(c, textvariable=self.ip_var, width=16).grid(row=0, column=1, padx=(4, 12))
        ttk.Label(c, text="ESP32 port (cameras/sensors)").grid(row=0, column=2)
        self.esp_box = ttk.Combobox(c, textvariable=self.esp_var, width=16, values=serial_ports() + [NO_ESP32],
                                    postcommand=lambda: self.esp_box.configure(values=serial_ports() + [NO_ESP32]))
        self.esp_box.grid(row=0, column=3, padx=(4, 12))
        self.connect_btn = ttk.Button(c, text="Connect", command=self.on_connect_toggle)
        self.connect_btn.grid(row=0, column=4)
        c.columnconfigure(5, weight=1)

        # position
        p = ttk.LabelFrame(r, text="Cart position", padding=8)
        p.grid(row=1, column=0, sticky="ew", padx=10, pady=4)
        p.columnconfigure(0, weight=1)
        self.pos_lbl = ttk.Label(p, text="—", font=("TkDefaultFont", 26, "bold"))
        self.pos_lbl.grid(row=0, column=0, sticky="w")
        stat = ttk.Frame(p)
        stat.grid(row=0, column=1, sticky="e")
        self.conn_lbl = ttk.Label(stat, text="Not connected", foreground="#777")
        self.homed_lbl = ttk.Label(stat, text="Homed: —")
        self.motion_lbl = ttk.Label(stat, text="Motion: —")
        self.stop_lbl = ttk.Label(stat, text="Stop: —")
        for i, w in enumerate((self.conn_lbl, self.homed_lbl, self.motion_lbl, self.stop_lbl)):
            w.grid(row=i, column=0, sticky="e")
        self.track = tk.Canvas(p, height=84, highlightthickness=0)
        self.track.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        self.track.bind("<Configure>", lambda e: self._draw_track())

        # movement
        m = ttk.LabelFrame(r, text="Move", padding=8)
        m.grid(row=2, column=0, sticky="ew", padx=10, pady=4)
        for i in range(3):
            m.columnconfigure(i, weight=1)
        self._btn(m, "◀  Upstream…", lambda: self.do_jog(downstream=False), 0, 0, self.motion_btns)
        self._btn(m, "Downstream  ▶", lambda: self.do_jog(downstream=True), 0, 1, self.motion_btns)
        self._btn(m, "Go to position…", self.do_goto, 0, 2, self.motion_btns)
        self._btn(m, f"Upstream end ({ccl.UPSTREAM_LIMIT_MM} mm)", lambda: self.do_absolute(ccl.UPSTREAM_LIMIT_MM), 1, 0, self.motion_btns)
        self._btn(m, f"Downstream end ({ccl.DOWNSTREAM_LIMIT_MM} mm)",
                  lambda: self.do_absolute(ccl.DOWNSTREAM_LIMIT_MM), 1, 1, self.motion_btns)

        # cameras & scans
        s = ttk.LabelFrame(r, text="Cameras and scans (need ESP32)", padding=8)
        s.grid(row=3, column=0, sticky="ew", padx=10, pady=4)
        for i in range(4):
            s.columnconfigure(i, weight=1)
        self._btn(s, "Take photo", self.do_photo, 0, 0, self.esp_btns)
        self._btn(s, "Measure distance", self.do_measure, 0, 1, self.esp_btns)
        self._btn(s, "Run bed scan…", self.do_bedscan, 0, 2, self.esp_btns)
        self._btn(s, "Run surface height scan…", self.do_surface, 0, 3, self.esp_btns)

        # stop + log + graph
        bottom = ttk.Frame(r)
        bottom.grid(row=4, column=0, sticky="nsew", padx=10, pady=(4, 10))
        bottom.columnconfigure(0, weight=1)
        bottom.rowconfigure(1, weight=1)
        sf = ttk.Frame(bottom)
        sf.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        sf.columnconfigure(0, weight=1)
        self.stop_btn = tk.Button(sf, text="STOP", font=("TkDefaultFont", 16, "bold"), bg="#c62828",
                                  fg="white", activebackground="#8e0000", activeforeground="white",
                                  command=self.on_stop, height=2)
        self.stop_btn.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.reset_btn = ttk.Button(sf, text="Reset stop", command=self.on_reset_stop)
        self.reset_btn.grid(row=0, column=1, sticky="ns")
        panes = tk.PanedWindow(bottom, orient="vertical", sashwidth=8, borderwidth=0)    # drag to resize
        panes.grid(row=1, column=0, sticky="nsew")
        lf = ttk.Frame(panes)
        lf.columnconfigure(0, weight=1)
        lf.rowconfigure(0, weight=1)
        self.log = tk.Text(lf, height=8, state="disabled", wrap="word")
        self.log.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(lf, command=self.log.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.log.configure(yscrollcommand=sb.set)
        self.graph = ScanGraph(panes)
        panes.add(lf, minsize=50, height=105, stretch="never")
        panes.add(self.graph, minsize=130, stretch="always")

    @staticmethod
    def _btn(parent, text, cmd, row, col, group):
        b = ttk.Button(parent, text=text, command=cmd)
        b.grid(row=row, column=col, sticky="ew", padx=3, pady=3, ipady=4)
        group.append(b)
        return b

    # ---- drawing --------------------------------------------------------------
    def _draw_track(self):
        c = self.track
        c.delete("all")
        w = max(c.winfo_width(), 200)
        pad = 46
        x0, x1, y = pad, w - pad, 48
        span = ccl.UPSTREAM_LIMIT_MM - ccl.DOWNSTREAM_LIMIT_MM

        def X(mm):
            return x0 + (ccl.UPSTREAM_LIMIT_MM - mm) / span * (x1 - x0)

        c.create_line(x0, y, x1, y, width=5, fill="#8a8a8a", capstyle="round")
        for mm in range(ccl.DOWNSTREAM_LIMIT_MM, ccl.UPSTREAM_LIMIT_MM + 1, 1000):
            x = X(mm)
            c.create_line(x, y - 4, x, y + 4, fill="#8a8a8a")
        for mm, label, color in ((ccl.UPSTREAM_LIMIT_MM, f"Upstream\n{ccl.UPSTREAM_LIMIT_MM}", "#444"),
                                 (ccl.DOWNSTREAM_LIMIT_MM, f"Downstream\n{ccl.DOWNSTREAM_LIMIT_MM}", "#444")):
            x = X(mm)
            c.create_line(x, y - 10, x, y + 10, width=2, fill=color)
            c.create_text(x, y + 24, text=label, fill=color, font=("TkDefaultFont", 8), justify="center")
        if self.pos_mm is not None:
            pos = min(max(self.pos_mm, ccl.DOWNSTREAM_LIMIT_MM - 200), ccl.UPSTREAM_LIMIT_MM + 200)
            x = X(pos)
            c.create_rectangle(x - 9, y - 22, x + 9, y - 8, fill="#d32f2f", outline="#7f0000")
            c.create_polygon(x - 6, y - 8, x + 6, y - 8, x, y - 1, fill="#d32f2f", outline="#7f0000")
        c.create_text(x0 - 4, 8, text="◀ upstream", anchor="w", fill="#666", font=("TkDefaultFont", 8))
        c.create_text(x1 + 4, 8, text="downstream ▶", anchor="e", fill="#666", font=("TkDefaultFont", 8))

    # ---- UI-thread queue pump -------------------------------------------------
    def _drain(self):
        try:
            text = ""
            while True:
                text += self.log_q.get_nowait()
        except queue.Empty:
            if text:
                self._append_log(text)
        try:
            while True:
                kind, data = self.ui_q.get_nowait()
                self._handle(kind, data)
        except queue.Empty:
            pass
        if not self._closing:
            self.root.after(100, self._drain)

    def _append_log(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text)
        extra = int(self.log.index("end-1c").split(".")[0]) - LOG_MAX_LINES
        if extra > 0:
            self.log.delete("1.0", f"{extra + 1}.0")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _handle(self, kind, data):
        if kind == "pos":
            self.pos_mm = data
            self.pos_lbl.configure(text=f"{data:,.2f} mm")
            self._draw_track()
        elif kind == "status":
            self.homed_lbl.configure(text="Homed: yes" if data["homed"] else "Homed: NO",
                                     foreground="#2e7d32" if data["homed"] else "#c62828")
            self.motion_lbl.configure(text="Motion: moving" if data["moving"] else "Motion: idle")
            self.stop_lbl.configure(text="Stop: LATCHED (press Reset stop)" if data["stopped"] else "Stop: clear",
                                    foreground="#c62828" if data["stopped"] else "#2e7d32")
        elif kind == "comm":
            ok = data is None
            self.conn_lbl.configure(text="Connected" if ok else f"Comm error: {data}",
                                    foreground="#2e7d32" if ok else "#c62828")
        elif kind == "connected":
            self.cart = data
            self.busy = False
            self.conn_lbl.configure(text="Connected", foreground="#2e7d32")
            if self.cart.esp32 is None:
                print("Connected to the cart only (no ESP32): camera and scan buttons are disabled.")
            threading.Thread(target=self._poll_loop, args=(self.cart,), daemon=True).start()
            self._update_buttons()
        elif kind == "disconnected":
            self.conn_lbl.configure(text="Not connected", foreground="#777")
            for lbl, t in ((self.homed_lbl, "Homed: —"), (self.motion_lbl, "Motion: —"), (self.stop_lbl, "Stop: —")):
                lbl.configure(text=t, foreground="")
            self.pos_lbl.configure(text="—")
            self.pos_mm = None
            self._draw_track()
            self._update_buttons()
        elif kind == "done":
            self.busy = False
            self._update_buttons()
        elif kind == "error":
            self._update_buttons()
            messagebox.showerror("Error", data, parent=self.root)
        elif kind == "scan":
            self.graph.load(*data)
        elif kind == "info":
            messagebox.showinfo("Done", data, parent=self.root)

    def _update_buttons(self):
        connected = self.cart is not None
        idle = connected and not self.busy
        has_esp = connected and self.cart.esp32 is not None
        for b in self.motion_btns:
            b.configure(state="normal" if idle else "disabled")
        for b in self.esp_btns:
            b.configure(state="normal" if idle and has_esp else "disabled")
        self.stop_btn.configure(state="normal" if connected else "disabled")
        self.reset_btn.configure(state="normal" if idle else "disabled")
        self.connect_btn.configure(text="Disconnect" if connected else "Connect",
                                   state="disabled" if self.busy else "normal")

    # ---- background threads ---------------------------------------------------
    def _poll_loop(self, cart):
        n = 0
        while self.cart is cart and not self._closing:
            try:
                self.ui_q.put(("pos", cart.get_position_mm()))
                if n % STATUS_EVERY == 0:
                    self.ui_q.put(("status", dict(homed=cart.get_home_successful(),
                                                  moving=cart.get_moving_status(),
                                                  stopped=cart.com.is_stopped(cart.cartAxle))))
                self.ui_q.put(("comm", None))
            except Exception as e:
                if self.cart is not cart:
                    break
                self.ui_q.put(("comm", str(e)[:60]))
            n += 1
            time.sleep(POLL_S)

    def run_task(self, name, fn, done_info=None):
        """Run fn() on a worker thread; only one task at a time. STOP bypasses this queue."""
        if self.busy or self.cart is None:
            return
        self.busy = True
        self.cancel.clear()
        self._update_buttons()
        cart = self.cart

        def runner():
            try:
                print(f"[{name}] started")
                fn()
                print(f"[{name}] finished")
                if done_info:
                    self.ui_q.put(("info", done_info))
            except (ACRMotionBlocked, bs.ScanCancelled) as e:
                print(f"[{name}] stopped: {e}")
            except ValueError as e:                      # e.g. target outside the travel limits
                print(f"[{name}] refused: {e}")
                self.ui_q.put(("error", str(e)))
            except Exception as e:
                print(f"[{name}] ERROR: {e!r}")
                traceback.print_exc()
                try:                                     # halt only if the cart is actually moving
                    if cart.get_moving_status():
                        cart.halt()
                except Exception:
                    pass
                self.ui_q.put(("error", f"{name} failed:\n\n{e}"))
            finally:
                self.ui_q.put(("done", None))

        threading.Thread(target=runner, daemon=True).start()

    # ---- connection -----------------------------------------------------------
    def on_connect_toggle(self):
        if self.cart is not None:
            cart, self.cart = self.cart, None
            self.ui_q.put(("disconnected", None))
            threading.Thread(target=self._close_quietly, args=(cart,), daemon=True).start()
            return
        ip = self.ip_var.get().strip()
        esp = self.esp_var.get().strip()
        esp = None if esp in ("", NO_ESP32) else esp
        self.busy = True
        self._update_buttons()
        print(f"Connecting to cart {ip}" + (f" and ESP32 {esp}" if esp else " (no ESP32)") + " ...")

        def work():
            try:
                cart = ccl.CameraCart18m(ip, esp32_port=esp or None)
            except Exception as e:
                print(f"Connect failed: {e!r}")
                self.ui_q.put(("error", f"Could not connect:\n\n{e}"))
                self.ui_q.put(("done", None))
                return
            self.ui_q.put(("connected", cart))

        threading.Thread(target=work, daemon=True).start()

    @staticmethod
    def _close_quietly(cart):
        try:
            cart.close()
        except Exception:
            pass

    # ---- actions --------------------------------------------------------------
    def do_jog(self, downstream):
        d = simpledialog.askfloat("Move downstream" if downstream else "Move upstream",
                                  "Distance (mm):", initialvalue=self.last_jog, minvalue=0.0,
                                  maxvalue=float(ccl.UPSTREAM_LIMIT_MM - ccl.DOWNSTREAM_LIMIT_MM),
                                  parent=self.root)
        if d is None:
            return
        self.last_jog = d
        cart = self.cart
        way = "downstream" if downstream else "upstream"
        self.run_task(f"Move {d:g} mm {way}", lambda: cart.jog_relative(d, downstream=downstream))

    def do_goto(self):
        start = round(self.pos_mm) if self.pos_mm is not None else 0
        v = simpledialog.askfloat("Go to position",
                                  f"Absolute position in mm ({ccl.DOWNSTREAM_LIMIT_MM} to {ccl.UPSTREAM_LIMIT_MM}):",
                                  initialvalue=start, minvalue=float(ccl.DOWNSTREAM_LIMIT_MM),
                                  maxvalue=float(ccl.UPSTREAM_LIMIT_MM), parent=self.root)
        if v is not None:
            self.do_absolute(v)

    def do_absolute(self, target_mm):
        cart = self.cart
        self.run_task(f"Go to {target_mm:g} mm", lambda: cart.jog_absolute(target_mm))

    def do_photo(self):
        cart = self.cart

        def work():
            ok = cart.capture_images_wireless()
            print("Cameras triggered." if ok else "Cart ESP32 did NOT confirm the trigger.")
        self.run_task("Take photo", work)

    def do_measure(self):
        cart = self.cart

        def work():
            pos = cart.get_position_mm()
            for u in sh.default_sensors():
                d = cart.get_distance(u.sensor_id)
                if d is None:
                    print(f"Sensor {u.sensor_id}: no valid reading. Check the sensor and ESP32 power.")
                else:
                    print(f"Sensor {u.sensor_id}: distance {d:.1f} mm, surface height "
                          f"{u.offset_z_mm - d:.1f} mm above the bed datum (cart at {pos:.1f} mm)")
        self.run_task("Measure distance", work)

    def do_bedscan(self):
        v = FieldsDialog(self.root, "Bed scan", [
            ("end", "End position (mm)", "int", bs.BEDSCAN_END_MM),
            ("step", "Step between photos (mm)", "int", bs.BEDSCAN_STEP_MM),
            ("direction", "Direction", "choice", bs.SCAN_DIRECTION, ["downstream", "upstream"]),
        ], intro="The cart will drive the whole range and fire the cameras at every stop. "
                 "Check the flume is clear and the cameras are on.").result
        if not v:
            return
        if not ccl.DOWNSTREAM_LIMIT_MM <= v["end"] <= ccl.UPSTREAM_LIMIT_MM or v["step"] == 0:
            messagebox.showerror("Invalid", f"End must be within {ccl.DOWNSTREAM_LIMIT_MM}..{ccl.UPSTREAM_LIMIT_MM} "
                                 "mm and the step must be non-zero.", parent=self.root)
            return
        cart = self.cart
        self.run_task("Bed scan", lambda: bs.bedscan_procedure(
            v["end"], v["step"], cart, direction=v["direction"], cancel=self.cancel),
            done_info="Bed scan complete.")

    def do_surface(self):
        v = FieldsDialog(self.root, "Surface height scan", [
            ("type", "Wet or dry scan", "choice", CHOOSE, list(sh.SCAN_TYPES)),
            ("end", "End position (mm)", "int", sh.SCAN_END_MM),
            ("mode", "Mode", "choice", "rapid", ["rapid", "steps"]),
            ("step", "Step size (steps mode, mm)", "int", sh.STEP_SIZE_MM),
        ], intro="Rapid records while driving; steps stops at each position. A CSV is written to the "
                 "folder the GUI was started from.").result
        if not v:
            return
        if not ccl.DOWNSTREAM_LIMIT_MM <= v["end"] <= ccl.UPSTREAM_LIMIT_MM or v["step"] == 0:
            messagebox.showerror("Invalid", f"End must be within {ccl.DOWNSTREAM_LIMIT_MM}..{ccl.UPSTREAM_LIMIT_MM} "
                                 "mm and the step must be non-zero.", parent=self.root)
            return
        cart = self.cart

        def work():
            cart.distance_sensors = sh.default_sensors()
            scanner = sh.SurfaceHeightScanner(cart, scan_end_mm=v["end"], step_mm=v["step"], scan_type=v["type"])
            self.scanner = scanner
            try:
                if v["mode"] == "rapid":
                    scanner.surface_height_procedure_rapid()
                else:
                    scanner.surface_height_procedure_steps()
            finally:
                self.scanner = None
                name = scanner.write_csv()               # keep whatever was recorded
            if scanner.error:
                raise bs.ScanCancelled(scanner.error + " The graph was not changed; "
                                       "use the Choose button to view a partial scan.")
            if name:
                self.ui_q.put(("scan", (v["type"], os.path.abspath(name))))
        self.run_task("Surface height scan", work, done_info="Surface height scan complete.")

    # ---- stop / reset / quit --------------------------------------------------
    def on_stop(self):
        print("*** STOP pressed ***")
        self.cancel.set()
        scanner = self.scanner
        if scanner:
            scanner.cancel(halt=False)
        cart = self.cart
        if cart:
            threading.Thread(target=self._halt, args=(cart,), daemon=True).start()

    @staticmethod
    def _halt(cart):
        try:
            cart.halt()
        except Exception as e:
            print(f"Halt failed: {e!r}")

    def on_reset_stop(self):
        cart = self.cart
        if cart is None:
            return

        def work():
            try:
                cart.reset_kill()
                print("Stop cleared. The cart can move again.")
            except Exception as e:
                print(f"Reset failed: {e!r}")
        threading.Thread(target=work, daemon=True).start()

    def on_close(self):
        if self.busy and self.cart is not None:
            if not messagebox.askyesno("Quit", "A task is running. Stop the cart and quit?", parent=self.root):
                return
            self.on_stop()
            time.sleep(0.6)
        self._closing = True
        cart, self.cart = self.cart, None
        if cart is not None:
            self._close_quietly(cart)
        sys.stdout, sys.stderr = sys.__stdout__, sys.__stderr__
        self.root.destroy()


def main():
    root = tk.Tk()
    CartApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
