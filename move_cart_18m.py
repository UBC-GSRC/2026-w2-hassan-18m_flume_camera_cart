"""
Move the 18m-flume cart from the command line.

    python move_cart_18m.py 0          # absolute: home (downstream end)
    python move_cart_18m.py 14600      # absolute: furthest upstream
    python move_cart_18m.py 500 --relative --upstream     # 500 mm upstream
Absolute moves require the cart to be homed. Ctrl-C decelerates the cart to a stop.
"""
import argparse

import CameraCart18m as ccl


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("target_mm", type=float, help="absolute position (0..14600), or distance with --relative")
    ap.add_argument("--relative", action="store_true")
    ap.add_argument("--upstream", action="store_true", help="with --relative: move upstream (default downstream)")
    args = ap.parse_args()

    with ccl.CameraCart18m() as cart:
        try:
            if args.relative:
                cart.jog_relative(abs(args.target_mm), downstream=not args.upstream)
            else:
                cart.jog_absolute(args.target_mm)
        except KeyboardInterrupt:
            cart.halt()
            print("Stopped by user at", cart.get_position()[1], "mm. Re-run any script to clear the stop.")
            return
        print("Complete. Position:", cart.get_position()[1], "mm")


if __name__ == "__main__":
    main()
