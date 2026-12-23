"""
Description: Surface-height scan with URM14 ultrasonic sensors on the 18m-flume cart.

Rapid mode records continuously while the cart drives; step mode stops at each position.
Writes surface_height_scan_<wet|dry>_YYYYMMDD-HHMMSS.csv (same columns as before) and plots the result.

    python surface_height_scan_18m.py wet      # or: dry

Water depth from two saved scans:
    depth = water_depth(load_scan_csv("..._wet_....csv"), load_scan_csv("..._dry_....csv"))
"""
import argparse
import csv
import math
import os
import threading
import time

import CameraCart18m as ccl
from acr_binary import ACRMotionBlocked
from URM14 import URM14

# X = along the flume (upstream), Y = cross-stream, Z = vertical from the flume bed
SCAN_END_MM = 7500            # absolute end of the scan; 0 is the downstream end
STEP_SIZE_MM = 140            # step mode only (sign ignored)
SAMPLE_PERIOD_S = 0.1         # rapid mode: pause between readings
MAX_BAD_READINGS = 10         # stop the cart after this many invalid readings / positions
POSITION_MARGIN_MM = 50       # positions beyond the travel limits by more than this are rejected


SCAN_TYPES = ("wet", "dry")
CSV_COLUMNS = ['sensor_id', 'upstream_x_mm', 'y_mm', 'surface_height_mm']


def load_scan_csv(path):
    """Read a scan CSV into {y_mm: [(flume_x_mm, height_mm), ...]}, sorted by x."""
    profiles = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        missing = [c for c in CSV_COLUMNS[1:] if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"{os.path.basename(path)} is not a surface height scan (missing {', '.join(missing)})")
        for row in reader:
            try:
                x, y, h = (float(row[c]) for c in CSV_COLUMNS[1:])
            except (TypeError, ValueError):
                raise ValueError(f"{os.path.basename(path)}, line {reader.line_num}: not a number") from None
            if not all(map(math.isfinite, (x, y, h))):
                raise ValueError(f"{os.path.basename(path)}, line {reader.line_num}: not a number")
            profiles.setdefault(y, []).append((x, h))
    if not profiles:
        raise ValueError(f"{os.path.basename(path)} has no readings")
    return {y: _merge_by_mm(points) for y, points in profiles.items()}


def _merge_by_mm(points):
    """Sort by x and average readings taken at the same millimetre (cart standing still)."""
    groups = {}
    for x, h in points:
        groups.setdefault(round(x), []).append((x, h))
    return [(sum(p[0] for p in g) / len(g), sum(p[1] for p in g) / len(g)) for _, g in sorted(groups.items())]


def interpolate(points, x):
    """Height at x by straight-line interpolation, or None outside the scanned range."""
    if not points or not points[0][0] <= x <= points[-1][0]:
        return None
    for (x0, h0), (x1, h1) in zip(points, points[1:]):
        if x <= x1:
            return h0 + (h1 - h0) * (x - x0) / (x1 - x0)
    return points[-1][1]


def water_depth(wet, dry):
    """Wet minus dry surface height at every wet reading, as {y_mm: [(flume_x_mm, depth_mm), ...]}.
    The two scans never sample identical positions, so the dry bed is interpolated. Only positions
    covered by both scans are returned, and negative values are kept so that errors are visible."""
    out = {}
    for y in wet.keys() & dry.keys():
        points = [(x, h - d) for x, h in wet[y] if (d := interpolate(dry[y], x)) is not None]
        if points:
            out[y] = points
    return out


def default_sensors():
    """The sensor layout used for scans (edit offsets here)."""
    return [
        URM14(offset_x_mm=100.0, offset_y_mm=50.0, offset_z_mm=820, sensor_id=1),
        URM14(offset_x_mm=10.0, offset_y_mm=100.0, offset_z_mm=820, sensor_id=2),
        URM14(offset_x_mm=10.0, offset_y_mm=150.0, offset_z_mm=820, sensor_id=3),
        URM14(offset_x_mm=10.0, offset_y_mm=200.0, offset_z_mm=820, sensor_id=4),
    ]


def time_elapsed(func):
    def wrapper(*args, **kwargs):
        start = time.time()
        result = func(*args, **kwargs)
        print(f"Execution time: {time.time() - start:.2f} seconds")
        return result
    return wrapper


class SurfaceHeightScanner:
    def __init__(self, cart: ccl.CameraCart18m, scan_end_mm=SCAN_END_MM, step_mm=STEP_SIZE_MM, scan_type=None):
        """scan_type: "wet", "dry" or None (unlabelled); it goes into the CSV file name."""
        if scan_type not in (None,) + SCAN_TYPES:
            raise ValueError("scan_type must be 'wet', 'dry' or None")
        self.scan_type = scan_type
        self.cart = cart
        self.scan_end_mm = scan_end_mm
        self.step_mm = step_mm
        self.heights, self.sensor_ids = [], []
        self.upstream_positions, self.cross_stream_positions = [], []
        self.bad_readings = 0
        self.error = None                      # set to a message if the scan had to be aborted
        self._stop = threading.Event()

    # ---- recording ----------------------------------------------------------
    def _sample(self, urm14: URM14) -> bool:
        """Take one reading. Position is the midpoint of reads before and after the
        measurement, because the ESP32 round trip takes a noticeable time."""
        p0 = self.cart.get_position()[1]
        height = self.cart.get_water_level(urm14.sensor_id, urm14.offset_z_mm)
        p1 = self.cart.get_position()[1]
        pos = (p0 + p1) / 2

        lo, hi = ccl.DOWNSTREAM_LIMIT_MM - POSITION_MARGIN_MM, ccl.UPSTREAM_LIMIT_MM + POSITION_MARGIN_MM
        if height is None or not lo <= pos <= hi:
            self.bad_readings += 1
            print(f"Bad reading (height={height}, position={pos:.2f}) [{self.bad_readings}/{MAX_BAD_READINGS}]")
            if self.bad_readings > MAX_BAD_READINGS:
                self._abort("Too many invalid readings. Check the sensor/ESP32 power and rerun.")
            return False
        self.upstream_positions.append(pos)
        self.heights.append(height)
        self.sensor_ids.append(urm14.sensor_id)
        self.cross_stream_positions.append(urm14.offset_y_mm)
        print(f"Position: {pos:.2f} mm, Surface Height: {height:.2f} mm, Sensor ID: {urm14.sensor_id}")
        return True

    def _abort(self, message, halt=True):
        if self.error is None:
            self.error = message
            print(message)
            self._stop.set()
            if halt:
                self.cart.halt()

    def cancel(self, halt=True):
        """Stop the scan (from another thread, e.g. a GUI). halt=False if the caller stops the cart itself."""
        self._abort("Scan cancelled by user.", halt=halt)

    def record_data_constant(self):
        try:
            while not self._stop.is_set():
                for urm14 in self.cart.distance_sensors:
                    if self._stop.is_set():
                        break
                    self._sample(urm14)
                time.sleep(SAMPLE_PERIOD_S)
        except Exception as e:                  # never let the recorder die silently
            self._abort(f"Recording thread failed: {e!r}")

    # ---- procedures -----------------------------------------------------------
    def surface_height_procedure_rapid(self):
        """Drive to scan_end_mm while recording continuously. Cart must start at 0."""
        self.cart.jog_absolute(0)
        recorder = threading.Thread(target=self.record_data_constant, daemon=True)
        recorder.start()
        try:
            self.cart.jog_absolute(self.scan_end_mm, blocking=True)
        except ACRMotionBlocked:
            self._abort(self.error or "Motion was stopped before the scan finished.")
        finally:
            self._stop.set()
            recorder.join()

        if self.error is None:
            print("Surface height scan complete.")
            time.sleep(1)
            print("Returning to home position.")
            self.cart.jog_absolute(0, blocking=True)
        else:
            print(f"Scan stopped early: {self.error} Rerun the scan; if the next one succeeds, "
                  "combine the two files together to get a complete scan.")

    def surface_height_procedure_steps(self):
        """Stop at every position, measure all sensors, move on."""
        for location in ccl.scan_locations(self.scan_end_mm, self.step_mm):
            if self._stop.is_set():
                return
            print(f"Moving to {location} mm\n")
            self.cart.jog_absolute(location, blocking=True)
            for urm14 in self.cart.distance_sensors:
                self._sample(urm14)
                if self.error:
                    return
        print("Surface height scan complete. Returning to home position.")
        self.cart.jog_absolute(0, blocking=True)

    # ---- output -----------------------------------------------------------------
    def flume_positions(self):
        """Positions as written to the CSV: the cart position itself, as before. The sensors'
        X offsets are not applied."""
        return list(self.upstream_positions)

    def write_csv(self):
        if not self.heights:
            print("No data to write.")
            return None
        label = f"{self.scan_type}_" if self.scan_type else ""
        name = f"surface_height_scan_{label}{time.strftime('%Y%m%d-%H%M%S')}.csv"
        with open(name, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(CSV_COLUMNS)
            w.writerows(zip(self.sensor_ids, self.flume_positions(), self.cross_stream_positions, self.heights))
        print("Wrote data to " + os.path.abspath(name))
        return name

    def graph_heights(self):
        if not self.heights:
            return
        try:
            import matplotlib.pyplot as plt
        except ImportError:
            print("matplotlib not installed (pip install matplotlib) -- skipping graph.")
            return
        xs = self.flume_positions()
        plt.figure(figsize=(10, 5))
        plt.ylim((-10, max(max(self.heights) + 10, 500)))
        for y in sorted(set(self.cross_stream_positions)):
            idx = [i for i, v in enumerate(self.cross_stream_positions) if v == y]
            plt.plot([xs[i] for i in idx], [self.heights[i] for i in idx], marker='o', label=y)
        plt.title(f"Surface Height Scan{f' ({self.scan_type})' if self.scan_type else ''}")
        plt.xlabel('Upstream Cart Position (mm)')
        plt.ylabel('Surface Height (mm)')
        plt.legend(title="Cross Stream Position (mm)")
        plt.grid()
        plt.show()


@time_elapsed
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("scan_type", choices=SCAN_TYPES, help="wet = water in the flume, dry = bed only")
    args = ap.parse_args()
    with ccl.CameraCart18m() as cart:
        for sensor in default_sensors():
            cart.add_urm14(sensor)
        scanner = SurfaceHeightScanner(cart, scan_type=args.scan_type)
        try:
            # Option 1: record while driving.   Option 2: stop at each step.
            scanner.surface_height_procedure_rapid()
            # scanner.surface_height_procedure_steps()
        except BaseException:           # includes Ctrl-C
            cart.halt()
            scanner.write_csv()         # keep whatever was recorded
            raise
        scanner.write_csv()
        scanner.graph_heights()


if __name__ == "__main__":
    main()
