#!/usr/bin/env python3
"""Offline tests for the independent touch-gesture module."""

import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("plant_bot", Path(__file__).with_name("plant_bot.py"))
plant_bot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plant_bot)


class FakeDevice:
    def __init__(self):
        self.events = []

    def touch(self, kind, x, y, finger=1):
        self.events.append((kind, x, y, finger))


class GestureTests(unittest.TestCase):
    def test_build_and_upgrade_coordinates(self):
        self.assertEqual(plant_bot.scaled_points((828, 1792), "build"), ((774, 905), (490, 1070)))
        self.assertEqual(plant_bot.scaled_points((828, 1792), "upgrade"), ((774, 905), (586, 1070)))

    def test_gesture_starts_moves_and_releases(self):
        fake = FakeDevice()
        with patch.object(plant_bot.time, "sleep"):
            plant_bot.drag(fake, (774, 905), (586, 1070), steps=5)
        self.assertEqual(fake.events[0][:3], (plant_bot.DOWN, 774, 905))
        self.assertEqual(fake.events[-1][:3], (plant_bot.UP, 586, 1070))
        self.assertEqual(len([x for x in fake.events if x[0] == plant_bot.MOVE]), 5)

    def test_releases_after_move_error(self):
        fake = FakeDevice()
        base = fake.touch
        def failing(kind, x, y, finger=1):
            if kind == plant_bot.MOVE:
                raise RuntimeError("touch error")
            return base(kind, x, y, finger)
        fake.touch = failing
        with patch.object(plant_bot.time, "sleep"):
            with self.assertRaises(RuntimeError):
                plant_bot.drag(fake, (774, 905), (586, 1070))
        self.assertEqual(fake.events[-1][0], plant_bot.UP)

    def test_screen_size_accepts_decimal_reply(self):
        # ZXTouch answers "0;;828.000000;;1792.000000" on the device
        class FakeConn:
            def sendall(self, data):
                pass
            def recv(self, n):
                return b"0;;828.000000;;1792.000000\r\n"
        device = plant_bot.ZXTouch.__new__(plant_bot.ZXTouch)
        device.conn, device.buffer = FakeConn(), bytearray()
        self.assertEqual(device.screen_size(), (828, 1792))

    def test_pinch_moves_two_fingers_and_lifts_both(self):
        fake = FakeDevice()
        with patch.object(plant_bot.time, "sleep"):
            plant_bot.pinch(fake, (300, 1200), 200, 400, steps=4)
        downs = [e for e in fake.events if e[0] == plant_bot.DOWN]
        ups = [e for e in fake.events if e[0] == plant_bot.UP]
        self.assertEqual(sorted(e[3] for e in downs), [1, 2])
        self.assertEqual(sorted(e[3] for e in ups), [1, 2])
        self.assertEqual({e[2] for e in ups}, {1000, 1400})  # final gap 400 around y=1200

    def test_rejects_different_screen_ratio(self):
        with self.assertRaises(ValueError):
            plant_bot.scaled_points((1024, 768), "upgrade")


if __name__ == "__main__":
    unittest.main()
