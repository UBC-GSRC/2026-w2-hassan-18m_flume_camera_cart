# 18m Flume Camera Cart

Controls the camera cart: moving it, bed scans with the cameras and surface height scans.

The motion controller library, `acr-binary`, lives in its own repository and is installed by
`requirements.txt`. Everything else is in this repository.

## Install (Windows or Linux)
    python -m venv .venv
    .venv\Scripts\activate            # Linux: source .venv/bin/activate
    pip install -r requirements.txt

Git must be installed.

To get a newer version of the library after it changes:

    pip install --force-reinstall --no-deps "acr-binary @ git+https://github.com/UBC-GSRC/acr-binary.git@main"

* Linux only: the GUI needs tkinter: `sudo apt install python3-tk`
* Linux only: serial access to the ESP32: `sudo usermod -aG dialout $USER` (then log out/in)

## Run the GUI
    python cart_gui.py

Pick the ESP32 port from the list (Windows `COM7`, Linux `/dev/ttyACM0`), or "None (cart only)" to
move the cart without the cameras/sensors. Defaults live at the top of `CameraCart18m.py`.
STOP decelerates the cart and blocks motion until you press **Reset stop**.

**Surface height scans** are marked wet or dry when you start them. The graph below the log shows the
last complete wet and dry scans and the water depth (wet minus dry). Use the Choose buttons to load saved
CSV files instead. Drag the divider between the log and the graph to resize them.

**Position offset:** jogging in ACR-View leaves a jog offset in the controller, which shifts absolute
moves by that distance. The offset is now measured before every absolute move and corrected, so the cart
stops where the readout says. It is printed in the log when it is not zero.

## Operating the hardware

### Before a scan
- Turn on the main power strip (left).
- For a bed scan, make sure the data ports on the top USB hub are off for every camera cable (no lights
  showing), otherwise the cameras cannot be triggered.
- Check the cameras are on and show a preview. If there is no preview, press the button to the right of
  the viewfinder that looks like a cartoon camera.
- The cart must be homed. If the window says "Homed: NO", move the cart home in ACR-View, then send
  `PROG0`, `REN`, `RES X1` in its Terminal Emulator, one at a time.

### Getting the images off the cameras
1. Turn the main power strip off and on again. The data cables sometimes do not connect otherwise.
2. Turn on every data port on the top USB hub and check that 5 cameras show up in File Explorer.
3. Copy the images into a folder named with the date and time, e.g. `bedscan_20260414-143000`.
4. Delete the images from the cameras, so they are not mixed into the next scan.
5. Turn off every data port on the hub, then the main power strip.

### Data files
Scans are saved in the folder the program was started from:
- `surface_height_scan_wet_YYYYMMDD-HHMMSS.csv` (or `dry`): sensor, position and height for each reading
- `bedscan_YYYYMMDD-HHMMSS.csv`: cart position for each photo

Turn off the main power strip when you are done, to give the electronics a break.

## Same thing from a script
    from CameraCart18m import CameraCart18m
    with CameraCart18m() as cart:
        cart.jog_absolute(1000)                 # mm from home (downstream end)
        cart.jog_relative(500, downstream=False)
        print(cart.get_position())

    from surface_height_scan_18m import load_scan_csv, water_depth
    depth = water_depth(load_scan_csv("wet.csv"), load_scan_csv("dry.csv"))   # {y_mm: [(x_mm, depth_mm)]}

`python surface_height_scan_18m.py wet` (or `dry`) runs a scan without the GUI.
`bedscan_18m.py`, `surface_height_scan_18m.py` and `move_cart_18m.py` still run on their own.
If you already have the `data_bridge_controller` package installed it is used instead of the bundled file.

## Tests (no hardware needed)
    python -m unittest test_18m_cart

## Other folders
- `analysis_scripts/`: slope analysis for the regions of interest in `config.toml` (also needs `pandas` and `scipy`)
