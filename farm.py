#!/usr/bin/env python3
"""Plant farm loop: find an empty spot nearby, walk there on real roads, Build all once,
Upgrade all until nothing upgrades any more (buildings maxed to 🗿), then on to the next spot.

Walking copies GeoShim's route mode: ~5 km/h, one small step about every 0.9 s, never a jump.
Usage:  python3 farm.py               (Ctrl+C stops; the player stays standing where it is)
        python3 farm.py --dry-run     (reads the screen and plans the next walk, moves/touches nothing)
"""
import argparse
import asyncio
import math
import os
import time

import geo
import screen
from device import Device

HERE = os.path.dirname(os.path.abspath(__file__))
ROADS = os.path.join(HERE, "data", "rotterdam_roads.json")

EMPTY_MAX = 4            # a spot is empty when at most this many buildings stand in the build ring
RING_M = screen.RING_M   # ~150 m
STEP_DISTANCES = (250, 330)  # how far away the next spot is looked for (m)
VISITED_M = 200          # never pick a spot this close to one already done
UPGRADE_EVERY = 1.5      # seconds between Upgrade all presses (the gesture itself takes ~0.6 s)
QUIET_ROUNDS = 3         # Upgrade alls in a row with no yellow bar = everything is maxed
SPOT_MAX_MIN = 30        # never stay longer than this at one spot
CAMERA_SETTLE = 5.0      # the camera re-centres on the player a few seconds after it stops


def log(*a):
    line = time.strftime("%H:%M:%S ") + " ".join(str(x) for x in a)
    print(line, flush=True)
    os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
    with open(os.path.join(HERE, "logs", time.strftime("farm-%Y%m%d.log")), "a") as f:
        f.write(line + "\n")


class World:
    """What has been seen so far, in metres east/north of where the run started."""

    def __init__(self, origin):
        self.origin = origin
        self.objects = []    # (east, north) of buildings
        self.seen = []       # (e0, n0, e1, n1) boxes of map that were on screen
        self.visited = []    # (east, north) of spots done or rejected

    def add_view(self, pos, img):
        v = screen.view(img)
        if not v.measured:
            return  # player/ring not found: don't record a view with a guessed scale
        pe, pn = geo.local_m(self.origin, pos)
        e0, n0, e1, n1 = v.visible_box_m()
        box = (pe + e0, pn + n0, pe + e1, pn + n1)
        self.objects = [o for o in self.objects
                        if not (box[0] <= o[0] <= box[2] and box[1] <= o[1] <= box[3])]
        for x, y in screen.objects(img, v):
            de, dn = v.to_metres(x, y)
            self.objects.append((pe + de, pn + dn))
        self.seen.append(box)

    def _seen_fraction(self, e, n):
        pts = [(e + RING_M * r * math.cos(a), n + RING_M * r * math.sin(a))
               for r in (0.0, 0.5, 0.9) for a in [k * math.pi / 6 for k in range(12 if r else 1)]]
        inside = sum(any(b[0] <= x <= b[2] and b[1] <= y <= b[3] for b in self.seen) for x, y in pts)
        return inside / len(pts)

    def crowding(self, e, n):
        """Estimated buildings in a ring centred at (e, n); unknown areas count as half full."""
        frac = self._seen_fraction(e, n)
        count = sum((o[0] - e) ** 2 + (o[1] - n) ** 2 <= RING_M ** 2 for o in self.objects)
        if frac < 0.25:
            return 8.0
        return count / frac

    def next_spot(self, pos, graph):
        pe, pn = geo.local_m(self.origin, pos)
        best = None
        for dist in STEP_DISTANCES:
            for k in range(16):
                a = k * math.pi / 8
                e, n = pe + dist * math.sin(a), pn + dist * math.cos(a)
                if any((v[0] - e) ** 2 + (v[1] - n) ** 2 < VISITED_M ** 2 for v in self.visited):
                    continue
                target = geo.offset(self.origin, e, n)
                node = graph.nearest(target, max_m=60)
                if node is None:  # water, rails, no walkable road nearby
                    continue
                score = self.crowding(e, n) + dist / 200.0
                if best is None or score < best[0]:
                    best = (score, graph.coords[node], k * 22.5, dist)
        return best


async def walk(dev, graph, start, goal, dry_run):
    points = graph.route(start, goal)
    if not points:
        log("no road route found")
        return start
    length = geo.path_length(points)
    log(f"walking {length:.0f} m on roads (~{length / (geo.WALK_KMH / 3.6) / 60:.1f} min at {geo.WALK_KMH:.0f} km/h)")
    if dry_run:
        return start
    w = geo.Walker(start, points)
    speed = geo.WALK_KMH / 3.6
    last = time.monotonic()
    while not w.done:
        await asyncio.sleep(geo.TICK_SEC)
        now = time.monotonic()
        dt = max(0.0, min(now - last, 2.0))
        last = now
        course = w.step(speed * dt)
        await dev.move(w.pos, speed, course if course >= 0 else -1)
    await dev.move(w.pos, 0, -1)  # arrived: stand still
    return w.pos


async def screen_on_map(dev, wait_sec=120):
    """A screenshot of the plain map; waits (touching nothing) while a menu or popup is open."""
    t0 = time.monotonic()
    warned = False
    while True:
        img = await dev.screenshot()
        if screen.on_map(img):
            return img
        if not warned:
            log("not on the map (menu/popup/locked?) - waiting, touching nothing")
            warned = True
        if time.monotonic() - t0 > wait_sec:
            raise RuntimeError("the map did not come back for 2 minutes")
        await asyncio.sleep(3)


async def farm_here(dev):
    """Build all once, then Upgrade all until no yellow bar shows up any more."""
    await screen_on_map(dev)
    dev.gesture("build")
    log("Build all")
    await asyncio.sleep(2.0)
    quiet, presses, t0 = 0, 0, time.monotonic()
    while quiet < QUIET_ROUNDS:
        if time.monotonic() - t0 > SPOT_MAX_MIN * 60:
            log(f"still upgrading after {SPOT_MAX_MIN} min, moving on")
            break
        await screen_on_map(dev)
        dev.gesture("upgrade")
        presses += 1
        await asyncio.sleep(0.8)
        img = await dev.screenshot()
        bars = screen.view(img).in_ring(screen.bars(img))
        quiet = 0 if bars else quiet + 1
        await asyncio.sleep(max(0.0, UPGRADE_EVERY - 0.8))
    log(f"done here: {presses} Upgrade alls in {(time.monotonic() - t0) / 60:.1f} min")
    return presses


async def main(args):
    graph = geo.RoadGraph(ROADS)
    dev = await Device().open()
    pos = await dev.position()
    world = World(pos)
    log("started", "(dry run)" if args.dry_run else "")
    try:
        while True:
            img = await screen_on_map(dev)
            world.add_view(pos, img)
            v = screen.view(img)
            here = len(v.in_ring(screen.objects(img, v), 0))
            if here <= EMPTY_MAX:
                log(f"{here} buildings in the ring: empty enough, planting")
                if not args.dry_run:
                    await farm_here(dev)
                    world.add_view(pos, await screen_on_map(dev))
            else:
                log(f"{here} buildings in the ring: full, looking further")
            world.visited.append(geo.local_m(world.origin, pos))
            spot = world.next_spot(pos, graph)
            if spot is None:
                log("no reachable spot left around here, stopping")
                break
            score, goal, heading, dist = spot
            log(f"next spot ~{dist} m towards {heading:.0f}° (crowding {score:.1f})")
            pos = await walk(dev, graph, pos, goal, args.dry_run)
            if args.dry_run:
                break
            await asyncio.sleep(CAMERA_SETTLE)
    finally:
        if not args.dry_run:
            try:  # stop walking where the player is right now (never back to an older point)
                await dev.move(await dev.position(), 0, -1)
            except Exception:
                pass
        dev.close()
        log("stopped")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true", help="read and plan only, move/touch nothing")
    try:
        asyncio.run(main(ap.parse_args()))
    except KeyboardInterrupt:
        pass
