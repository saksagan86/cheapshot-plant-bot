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


class CruiseTests(unittest.TestCase):
    def test_speed_stays_in_range_and_changes_smoothly(self):
        import random
        c = geo.Cruise(17, 23, rng=random.Random(1))
        prev, changes = c.kmh, 0
        for _ in range(600):           # 10 minutes in 1 s steps
            v = c.step(1.0)
            self.assertTrue(17 <= v <= 23)
            self.assertLessEqual(abs(v - prev), 0.5 + 1e-9)
            changes += abs(v - prev) > 1e-6
            prev = v
        self.assertLess(changes, 300)  # mostly holding a speed, not constantly changing


if __name__ == "__main__":
    unittest.main()


class DriveTests(unittest.TestCase):
    def test_drive_is_smooth_stays_under_limits_and_stops_at_the_end(self):
        import random
        start = (51.9, 4.47)
        # 2 km of motorway, a right-angle turn, then 500 m of town road
        a = geo.offset(start, 0, 2000)
        b = geo.offset(a, 500, 0)
        car = geo.Drive([start, a, b], [(100, 120), (40, 50)], random.Random(2))
        prev, prev_v, t = start, 0.0, 0.0
        while not car.done:
            pos, v, heading = car.step(0.9)
            t += 0.9
            self.assertLessEqual(geo.distance_m(prev, pos), v * 0.9 + 0.01)   # no jumps
            self.assertLessEqual(v - prev_v, geo.Drive.ACC * 0.9 + 1e-6)       # gentle speeding up
            self.assertLessEqual(prev_v - v, geo.Drive.BRAKE * 0.9 + 1e-6)     # and braking
            self.assertLessEqual(v * 3.6, 120 + 1e-6)
            if car.seg == 1 and geo.distance_m(pos, a) > 50:
                self.assertLessEqual(v * 3.6, 50 + 1e-6)                       # town limit kept
            prev, prev_v = pos, v
            self.assertLess(t, 600)
        self.assertLess(geo.distance_m(prev, b), 1.0)

    def test_motorway_speeds(self):
        self.assertEqual(geo.car_speed_range({"highway": "motorway", "maxspeed": "100"}), (100, 120))
        self.assertEqual(geo.car_speed_range({"highway": "residential"}), (20, 30))
        self.assertEqual(geo.car_speed_range({"highway": "primary", "maxspeed": "50"}), (40, 50))


class ForeignTests(unittest.TestCase):
    def test_overlap(self):
        import farm
        self.assertAlmostEqual(farm.overlap(0), 1.0)
        self.assertEqual(farm.overlap(2 * farm.RING_M), 0.0)
        self.assertTrue(0 < farm.overlap(farm.RING_M) < 0.5)

    def test_mostly_foreign(self):
        import farm
        self.assertTrue(farm.mostly_foreign(13, 2))     # 2 mushrooms ours, faded cacti theirs
        self.assertFalse(farm.mostly_foreign(13, 11))   # ours: nearly all upgrade
        self.assertFalse(farm.mostly_foreign(4, 0))     # too few plants to judge

    def test_foreign_circle_not_counted(self):
        import farm
        w = farm.World((51.9, 4.5))
        w.samples = [(0.0, 0.0, 13.0, 13.0), (400.0, 0.0, 13.0, 13.0)]
        w.mark_foreign((51.9, 4.5))
        self.assertEqual(w.plants_in(0, 0), 0)
        self.assertEqual(w.plants_in(400, 0), 13)


class UpgradePriorityTests(unittest.TestCase):
    def test_skip_mostly_maxed_circle(self):
        import farm
        best = (0, (0, 0), 0, 300, 17, 12)                 # 12 low-level plants nearby
        self.assertTrue(farm.should_skip_for_plants(1, best))
        self.assertFalse(farm.should_skip_for_plants(8, best))   # enough here: upgrade them
        self.assertFalse(farm.should_skip_for_plants(1, None))   # nothing better: stay
        self.assertFalse(farm.should_skip_for_plants(3, best[:5] + (6,)))  # only a bit better


class ReopenTests(unittest.TestCase):
    """The game is opened again only after an iOS kill, with GeoShim steadily holding the spot."""

    class FakeDevice:
        def __init__(self, reason, statuses):
            self.reason, self.statuses, self.opened = reason, list(statuses), 0

        async def ios_killed_game(self, since):
            return self.reason

        async def geoshim_status(self):
            return self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]

        async def open_game(self):
            self.opened += 1

    HOLD = {"enabled": True, "has_coordinate": True, "serving": True, "latitude": 51.88, "longitude": 4.49}

    def run_case(self, reason, statuses):
        import asyncio
        import farm
        dev = self.FakeDevice(reason, statuses)
        farm._reopens.clear()
        old_log, old_sleep = farm.log, asyncio.sleep
        farm.log = lambda *a: None
        async def no_wait(_):
            pass
        farm.asyncio.sleep = no_wait
        try:
            opened = asyncio.run(farm.reopen_after_ios_kill(dev))
        finally:
            farm.log, farm.asyncio.sleep = old_log, old_sleep
        return opened, dev.opened

    def test_ios_kill_same_spot_reopens(self):
        self.assertEqual(self.run_case("per-process-limit", [self.HOLD]), (True, 1))

    def test_closed_by_user_stays_closed(self):
        self.assertEqual(self.run_case(None, [self.HOLD]), (False, 0))

    def test_geoshim_off_stays_closed(self):
        off = dict(self.HOLD, enabled=False, serving=False)
        self.assertEqual(self.run_case("per-process-limit", [off]), (False, 0))

    def test_location_moving_stays_closed(self):
        moved = dict(self.HOLD, latitude=51.89)   # ~1 km away
        self.assertEqual(self.run_case("per-process-limit", [self.HOLD, moved]), (False, 0))


class GoHomeTests(unittest.TestCase):
    """--go-home walks on roads to the home point in small steps and stands still there."""

    class FakeDevice:
        def __init__(self, pos):
            self.pos, self.moves = pos, []

        async def position(self):
            return self.pos

        async def move(self, pos, speed, course):
            self.moves.append((pos, speed))
            self.pos = pos

        def close(self):
            pass

    def test_walks_home_without_jumps(self):
        import asyncio
        import os
        import types
        import farm
        if not os.path.exists(farm.ROADS):
            self.skipTest("road data not downloaded (data/, see README)")
        start, home = (51.9225, 4.47917), (51.9170, 4.4840)
        dev = self.FakeDevice(start)
        clock = [0.0]
        def tick():
            clock[0] += 1.0
            return clock[0]
        async def no_wait(_):
            pass
        async def fake_connect():
            return dev
        saved = (farm.connect, farm.log, farm.asyncio.sleep, farm.time.monotonic, farm.CONTROLLER)
        farm.connect, farm.log, farm.asyncio.sleep, farm.time.monotonic, farm.CONTROLLER = (
            fake_connect, lambda *a: None, no_wait, tick, None)
        try:
            args = types.SimpleNamespace(go_home=home, travel="road", home_stop=False)
            asyncio.run(farm.go_home(args))
        finally:
            farm.connect, farm.log, farm.asyncio.sleep, farm.time.monotonic, farm.CONTROLLER = saved
        self.assertLess(geo.distance_m(dev.pos, home), 2.0)
        self.assertEqual(dev.moves[-1][1], 0)                    # standing still at the end
        steps = [geo.distance_m(a[0], b[0]) for a, b in zip(dev.moves, dev.moves[1:])]
        self.assertLess(max(steps), 2.0 * geo.WALK_KMH_RANGE[1] / 3.6 + 1)   # never a jump
