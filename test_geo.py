#!/usr/bin/env python3
"""Offline checks for walking: steps are small (no jumps) and end exactly on the route's end."""
import unittest

import geo


class WalkerTests(unittest.TestCase):
    def test_steps_never_jump(self):
        start = (51.9, 4.47)
        points = [geo.offset(start, 0, 40), geo.offset(start, 60, 40), geo.offset(start, 60, -20)]
        w = geo.Walker(start, points)
        speed, dt = geo.WALK_KMH / 3.6, 2.0  # worst case: the tick is capped at 2 s
        prev = w.pos
        steps = 0
        while not w.done:
            course = w.step(speed * dt)
            self.assertLessEqual(geo.distance_m(prev, w.pos), speed * dt + 0.01)
            self.assertTrue(0 <= course < 360)
            prev = w.pos
            steps += 1
        self.assertEqual(w.pos, points[-1])
        self.assertGreater(steps, 140 / (speed * dt) - 1)

    def test_heading_follows_the_route(self):
        start = (51.9, 4.47)
        w = geo.Walker(start, [geo.offset(start, 0, 50)])
        self.assertAlmostEqual(w.step(1.0), 0.0, delta=0.5)        # north
        w = geo.Walker(start, [geo.offset(start, 50, 0)])
        self.assertAlmostEqual(w.step(1.0), 90.0, delta=0.5)       # east


if __name__ == "__main__":
    unittest.main()
