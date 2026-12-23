"""
Description: Bed scan with the 18m-flume camera cart. The cart steps along the flume and
fires the DSLR relays (via the ESP32 bridge) at every stop. If anything fails, or you press
Ctrl-C, the cart decelerates to a stop instead of carrying on.

Writes bedscan_YYYYMMDD-HHMMSS.csv next to the script: one row per photo with the commanded
and measured cart position, so photos can be matched to positions later.
"""
import csv
import os
import threading
import time

import CameraCart18m as ccl

# Coordinates: 0 = home (downstream end), positive = upstream, limit 14600.
BEDSCAN_END_MM = 14600       # furthest position to photograph (absolute)
BEDSCAN_STEP_MM = 140         # distance between photos (sign ignored)
AUTOFOCUS_DELAY_S = 2         # let all cameras autofocus before the next move. Reduce if needed
TRIGGER_ATTEMPTS = 3          # retries if the cart's ESP32 does not confirm the trigger

# "upstream":   start at 0 and photograph while travelling upstream (what camera_bedscan.py did).
# "downstream": go to the far end first, then photograph travelling back to 0.
SCAN_DIRECTION = "upstream"


class ScanCancelled(Exception):
    pass


def time_elapsed(func):
    def wrapper(*args, **kwargs):
        start = time.time()
        result = func(*args, **kwargs)
        print(f"Execution time: {time.time() - start:.2f} seconds")
        return result
    return wrapper


def trigger_with_retries(cart: ccl.CameraCart18m) -> bool:
    for attempt in range(1, TRIGGER_ATTEMPTS + 1):
        if cart.capture_images_wireless():
            return True
        print(f"Camera trigger not confirmed (attempt {attempt}/{TRIGGER_ATTEMPTS})")
    return False


def bedscan_locations(end_mm=BEDSCAN_END_MM, step_mm=BEDSCAN_STEP_MM, direction=SCAN_DIRECTION):
    locations = ccl.scan_locations(end_mm, step_mm, start_mm=0)
    if direction == "downstream":
        locations.reverse()
    elif direction != "upstream":
        raise ValueError("direction must be 'downstream' or 'upstream'")
    return locations


def bedscan_procedure(end_mm: int, step_mm: int, cart: ccl.CameraCart18m,
                      direction=SCAN_DIRECTION, log_path=None,
                      cancel: threading.Event = None, progress=None):
    """cancel: optional Event; set it to stop the scan cleanly between photos.
    progress: optional callback progress(index, total, location_mm)."""
    cancel = cancel or threading.Event()
    if not cart.get_home_status():
        raise Exception("Camera cart has not been homed. Please home the cart before starting the bed scan.")
    if not ccl.DOWNSTREAM_LIMIT_MM <= end_mm <= ccl.UPSTREAM_LIMIT_MM:
        raise ValueError(f"Scan end {end_mm} mm is outside {ccl.DOWNSTREAM_LIMIT_MM}..{ccl.UPSTREAM_LIMIT_MM} mm")

    locations = bedscan_locations(end_mm, step_mm, direction)
    log_path = log_path or f"bedscan_{time.strftime('%Y%m%d-%H%M%S')}.csv"

    print(f"Moving to the start of the scan ({locations[0]} mm).")
    cart.jog_absolute(locations[0])

    with open(log_path, "w", newline="") as f:
        log = csv.writer(f)
        log.writerow(["photo_index", "commanded_mm", "actual_mm", "time", "trigger_confirmed"])
        for i, location in enumerate(locations):
            if cancel.is_set():
                raise ScanCancelled("cancelled before photo %d of %d" % (i + 1, len(locations)))
            if progress:
                progress(i, len(locations), location)
            print(f"Moving to {location} mm ({i + 1}/{len(locations)})\n")
            cart.jog_absolute(location, blocking=True)
            actual = cart.get_position()[1]
            print(f"Capturing image at {location} mm (actual {actual} mm)\n")
            ok = trigger_with_retries(cart)
            log.writerow([i, location, actual, time.strftime("%H:%M:%S"), ok])
            f.flush()
            if not ok:
                raise RuntimeError(f"Cameras did not confirm the trigger at {location} mm; scan aborted.")
            if cancel.wait(AUTOFOCUS_DELAY_S):          # interruptible sleep
                raise ScanCancelled("cancelled after photo %d of %d" % (i + 1, len(locations)))

    print(f"Bed scan complete ({len(locations)} photos). Position log: {os.path.abspath(log_path)}")
    if locations[-1] != 0:
        print("Returning to 0 mm.")
        cart.jog_absolute(0, blocking=True)


@time_elapsed
def main():
    with ccl.CameraCart18m() as cart:
        try:
            bedscan_procedure(BEDSCAN_END_MM, BEDSCAN_STEP_MM, cart)
        except BaseException:          # includes Ctrl-C
            cart.halt()
            print("Cart stopped. Creating a new CameraCart18m (re-running a script) clears the stop.")
            raise


if __name__ == "__main__":
    main()
