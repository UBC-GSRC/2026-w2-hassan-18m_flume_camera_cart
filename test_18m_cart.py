"""Run: python -m unittest test_18m_cart -v     (simulated controller, no hardware needed)"""
import csv
import os
import tempfile
import unittest

import CameraCart18m as ccl
import surface_height_scan_18m as sh
from acr_binary.addresses import AxisBit
from acr_binary.simulator import PPU, FakeController


class TestOffset(unittest.TestCase):
    def setUp(self):
        self.fake = FakeController()
        self.fake.flags.add(AxisBit.FOUND_HOME)
        self._ppu, ccl.ENCODER_MM_PER_COUNT = ccl.ENCODER_MM_PER_COUNT, 1 / PPU
        self.cart = None

    def tearDown(self):
        ccl.ENCODER_MM_PER_COUNT = self._ppu
        if self.cart:
            self.cart.close()

    def open_cart(self, offset_mm):
        self.fake.jog_offset[0] = self.fake.positions[0] = int(offset_mm * PPU)
        self.cart = ccl.CameraCart18m("127.0.0.1", esp32_port=None, port=self.fake.port)
        return self.cart

    def test_absolute_moves_land_on_target_despite_jog_offset(self):
        cart = self.open_cart(-150)
        self.assertAlmostEqual(cart.position_offset_mm, -150)
        for target in (11000, 500, 0, 0):
            cart.jog_absolute(target)
            self.assertAlmostEqual(cart.get_position_mm(), target, places=2)

    def test_no_offset_is_unchanged(self):
        cart = self.open_cart(0)
        cart.jog_absolute(11000)
        self.assertEqual(self.fake.commanded[0], 11000 * PPU)
        self.assertAlmostEqual(cart.get_position_mm(), 11000, places=2)

    def test_offset_that_appears_later_is_picked_up(self):
        cart = self.open_cart(0)
        self.fake.jog_offset[0] = -40 * int(PPU); self.fake.positions[0] -= 40 * int(PPU)
        cart.jog_absolute(1000)
        self.assertAlmostEqual(cart.get_position_mm(), 1000, places=2)

    def test_relative_move_and_limits(self):
        cart = self.open_cart(-150)
        cart.jog_relative(400, downstream=False)
        self.assertAlmostEqual(cart.get_position_mm(), 250, places=2)
        with self.assertRaises(ValueError):
            cart.jog_absolute(14700)
        with self.assertRaises(ValueError):
            cart.jog_relative(300)


class TestDepth(unittest.TestCase):
    def test_depth_interpolates_and_stays_in_overlap(self):
        depth = sh.water_depth({300: [(0, 200), (50, 210), (150, 220), (900, 1)]}, {300: [(10, 100), (200, 119)]})
        self.assertEqual(depth, {300: [(50, 210 - 104), (150, 220 - 114)]})

    def test_csv_round_trip_merges_standstill_readings(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.csv")
            with open(p, "w", newline="") as f:
                w = csv.writer(f)
                w.writerow(sh.CSV_COLUMNS)
                w.writerows([[1, 200.0, 300, 12], [1, 100.1, 300, 10], [1, 100.2, 300, 14]])
            got = sh.load_scan_csv(p)[300.0]
            self.assertEqual([h for _, h in got], [12, 12])
            with open(p, "w") as f:
                f.write("a,b\n1,2\n")
            with self.assertRaises(ValueError):
                sh.load_scan_csv(p)


if __name__ == "__main__":
    unittest.main()
