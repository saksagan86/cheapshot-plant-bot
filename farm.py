#!/usr/bin/env python3
"""Plant farm loop: pick a spot nearby, walk there on real roads, Build all once,
Upgrade all until nothing upgrades any more (buildings maxed to 🗿), then on to the next spot.

Modes (how the next spot is picked):
  empty    the emptiest ring nearby (most room for Build all)
  upgrade  the ring with the most low-level plants (🌵🌻🌹🌺🍄🌳🌲🎄) to push up to 🗿
  auto     empty first; once no really empty ring is near, upgrade (default)
🗿 and everything above it (mountains, castles) is left alone.

Walking copies GeoShim's route mode: small steps about every 0.9 s, never a jump.
Usage:  python3 farm.py [--mode auto|empty|upgrade]   (Ctrl+C stops; the player stays where it is)
        python3 farm.py --dry-run     (reads the screen and plans the next walk, moves/touches nothing)
"""
import argparse
import asyncio
import json
import math
import os
import time
import urllib.request

import geo
import screen
from device import Device

HERE = os.path.dirname(os.path.abspath(__file__))
ROADS = os.path.join(HERE, "data", "rotterdam_roads.json")

RING_M = screen.RING_M   # ~150 m: Build all and Upgrade all work on everything inside this ring
STEP_DISTANCES = (60, 90, 120, 160, 200)  # where the next ring centre is looked for (m, straight line)
VISITED_M = 60           # never pick a spot this close to one already tried
WALK_COST_M = 150        # 150 m more walking is worth one more free place in the ring
UNKNOWN_CROWDING = 12.0  # a ring mostly off-screen so far counts as about half full
EMPTY_ENOUGH = 5         # auto mode: the small circle holds ~15-18; at most this many = empty
MIN_PLANTS = 3           # upgrade mode: only walk to rings with at least this many low-level plants
UPGRADE_EVERY = 1.5      # seconds between Upgrade all presses (the gesture itself takes ~0.6 s)
QUIET_SEC = 25           # no yellow bar seen for this long = everything here is maxed
MIN_STAY_SEC = 60        # low-level upgrades finish in a second or two, between two (slow) screenshots
SPOT_MAX_MIN = 30        # never stay longer than this at one spot
CAMERA_SETTLE = 5.0      # the camera re-centres on the player a few seconds after it stops
RING_PX_OK = (200, 300)  # zoom the map so the small circle is about this big (normal zoom: 309 px)
RING_PX_TARGET = 250
AUTO_ZOOM = False        # off: the pinch was taken as a tap on the phone (opened a building panel)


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
        self.plants = []     # (east, north) of low-level plants (🌵..🎄)
        self.seen = []       # (e0, n0, e1, n1) boxes of map that were on screen
        self.visited = []    # (east, north) of spots done or rejected

    def add_view(self, pos, img):
        v = screen.view(img)
        if not v.measured:
            return  # player/ring not found: don't record a view with a guessed scale
        pe, pn = geo.local_m(self.origin, pos)
        e0, n0, e1, n1 = v.visible_box_m()
        box = (pe + e0, pn + n0, pe + e1, pn + n1)
        def inside(o):
            return box[0] <= o[0] <= box[2] and box[1] <= o[1] <= box[3]
        self.objects = [o for o in self.objects if not inside(o)]
        self.plants = [o for o in self.plants if not inside(o)]
        for x, y in screen.objects(img, v):
            de, dn = v.to_metres(x, y)
            self.objects.append((pe + de, pn + dn))
        for x, y in screen.plants(img, v):
            de, dn = v.to_metres(x, y)
            self.plants.append((pe + de, pn + dn))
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
        # zoomed out, neighbouring buildings can merge into one object; plants are counted apart
        count = max(count, self.plants_in(e, n))
        if frac < 0.25:
            return UNKNOWN_CROWDING
        return count / frac

    def plants_in(self, e, n):
        """Low-level plants seen in a ring centred at (e, n) (unseen parts count as none)."""
        return sum((o[0] - e) ** 2 + (o[1] - n) ** 2 <= RING_M ** 2 for o in self.plants)

    def next_spot(self, pos, graph, mode):
        """(mode used, (score, goal, heading, road metres, buildings, plants)) or (mode, None)."""
        if mode == "auto":
            empty = self.next_spot(pos, graph, "empty")[1]
            if empty and empty[4] <= EMPTY_ENOUGH:
                return "empty", empty
            up = self.next_spot(pos, graph, "upgrade")[1]
            return ("upgrade", up) if up else ("empty", empty)
        pe, pn = geo.local_m(self.origin, pos)
        best = None
        for dist in STEP_DISTANCES:
            for k in range(16):
                a = k * math.pi / 8
                e, n = pe + dist * math.sin(a), pn + dist * math.cos(a)
                if any((v[0] - e) ** 2 + (v[1] - n) ** 2 < VISITED_M ** 2 for v in self.visited):
                    continue
                target = geo.offset(self.origin, e, n)
                node = graph.nearest(target, max_m=40)
                if node is None:  # water, rails, no walkable road nearby
                    continue
                route = graph.route(pos, graph.coords[node])
                if not route:
                    continue
                road_m = geo.path_length(route)
                if road_m > 3 * dist + 60:  # the road goes far around (water, rails): skip
                    continue
                crowd, plants = self.crowding(e, n), self.plants_in(e, n)
                if mode == "empty":
                    score = crowd + road_m / WALK_COST_M
                else:
                    if plants < MIN_PLANTS:
                        continue
                    score = -plants + road_m / WALK_COST_M
                if best is None or score < best[0]:
                    best = (score, graph.coords[node], k * 22.5, round(road_m), crowd, plants)
        return mode, best


CONTROLLER = None  # URL of the web panel (panel/server.mjs) when started from it


def _panel(path, data=None):
    """Call the web panel's API (as the bot: it may walk while manual control is locked)."""
    req = urllib.request.Request(CONTROLLER + path, method="POST" if data is not None else "GET",
                                 data=None if data is None else json.dumps(data).encode(),
                                 headers={"Content-Type": "application/json", "X-Plant-Bot": "1"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"panel {path}: {json.loads(e.read()).get('error', e.code)}") from None


async def walk_via_panel(start, points):
    """Hand the road route to the web panel, which steps GeoShim (and shows it on its map)."""
    await asyncio.to_thread(_panel, "/api/route/start", {
        "lat": start[0], "lon": start[1], "points": [{"lat": a, "lon": b} for a, b in points],
        "speedKmh": geo.WALK_KMH, "stopOnFinish": False})
    try:
        while True:
            await asyncio.sleep(1.0)
            r = (await asyncio.to_thread(_panel, "/api/route/status"))["route"]
            if r["state"] == "completed":
                return r["lat"], r["lon"]
            if r["state"] in ("error", "cancelled", "idle"):
                raise RuntimeError(f"walk ended: {r.get('message') or r['state']}")
    except (asyncio.CancelledError, KeyboardInterrupt):
        try:  # stop walking where the player is
            await asyncio.to_thread(_panel, "/api/route/cancel", {})
        except Exception:
            pass
        raise


async def walk(dev, graph, start, goal, dry_run):
    points = graph.route(start, goal)
    if not points:
        log("no road route found")
        return start
    length = geo.path_length(points)
    log(f"walking {length:.0f} m on roads (~{length / (geo.WALK_KMH / 3.6) / 60:.1f} min at {geo.WALK_KMH:.0f} km/h)")
    if dry_run:
        return start
    if CONTROLLER:
        return await walk_via_panel(start, points)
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


async def ensure_zoom(dev):
    """Pinch until the small circle has a readable size: zoomed far out, buildings and the mods
    dropped by police merge together and spots are misjudged. Returns the last screenshot."""
    for _ in range(4):
        img = await screen_on_map(dev)
        v = screen.view(img)
        if v.measured and RING_PX_OK[0] <= v.ring_px <= RING_PX_OK[1]:
            return img
        factor = RING_PX_TARGET / v.ring_px if v.measured else 1.8
        log(f"zoom: circle {v.ring_px if v.measured else '?'} px, pinching x{factor:.2f}")
        await asyncio.to_thread(dev.pinch, factor)
        await asyncio.sleep(1.5)
    return await screen_on_map(dev)


async def farm_here(dev):
    """Build all once, then Upgrade all until no yellow bar shows up any more.

    Pressing and looking run side by side: a screenshot takes 3-4 s over Wi-Fi, so waiting for
    one after every press would slow the pressing down to one every ~6 s.
    """
    await screen_on_map(dev)
    await asyncio.to_thread(dev.gesture, "build")
    log("Build all")
    await asyncio.sleep(2.0)
    t0 = time.monotonic()
    state = {"presses": 0, "on_map": True, "seen_at": time.monotonic(), "done": False}

    async def press():
        while not state["done"]:
            fresh = time.monotonic() - state["seen_at"] < 8.0
            if state["on_map"] and fresh:  # never press blind or over a menu/popup
                await asyncio.to_thread(dev.gesture, "upgrade")
                state["presses"] += 1
            await asyncio.sleep(UPGRADE_EVERY)

    presser = asyncio.create_task(press())
    busy, last_bar = 0, time.monotonic()
    try:
        while time.monotonic() - last_bar < QUIET_SEC or time.monotonic() - t0 < MIN_STAY_SEC:
            if time.monotonic() - t0 > SPOT_MAX_MIN * 60:
                log(f"still upgrading after {SPOT_MAX_MIN} min, moving on")
                break
            if presser.done():
                presser.result()  # re-raises a lost connection
            img = await dev.screenshot()
            state["seen_at"] = time.monotonic()
            state["on_map"] = screen.on_map(img)
            if not state["on_map"]:
                continue
            bars = screen.bars(img)  # anywhere on the map: Upgrade all also reaches plants outside the ring
            if bars:
                busy += 1
                last_bar = time.monotonic()
    finally:
        state["done"] = True
        await presser
    if busy:
        log(f"done here: {state['presses']} Upgrade alls ({busy} checks with bars) in {(time.monotonic() - t0) / 60:.1f} min")
    else:
        log("nothing built or upgraded here (full, or out of money?)")
    return busy


async def connect():
    """Open the phone, retrying every 5 s while it is unreachable (cable out, Wi-Fi gone, locked)."""
    warned = False
    while True:
        dev = Device()
        try:
            return await dev.open()
        except Exception as e:
            dev.close()
            if not warned:
                log(f"phone not reachable ({type(e).__name__}: {e}), retrying every 5 s")
                warned = True
            await asyncio.sleep(5)


async def main(args):
    graph = geo.RoadGraph(ROADS)
    dev = await connect()
    pos = await dev.position()
    world = World(pos)
    idle = 0
    log(f"started, mode {args.mode}", "(dry run)" if args.dry_run else "")
    try:
        while True:
            try:
                img = await ensure_zoom(dev) if AUTO_ZOOM and not args.dry_run else await screen_on_map(dev)
                world.add_view(pos, img)
                v = screen.view(img)
                plants_here = len(v.in_ring(screen.plants(img, v), 0))
                here = max(len(v.in_ring(screen.objects(img, v), 0)), plants_here)
                log(f"here: {here} buildings, {plants_here} low-level plants in the ring")
                # Empty spots come first: in a full spot don't stop to build/upgrade when the mode
                # is "empty", or (auto) when an empty spot is reachable nearby.
                skip = False
                if here > EMPTY_ENOUGH and args.mode in ("empty", "auto"):
                    if args.mode == "empty":
                        skip = True
                    else:
                        empty = world.next_spot(pos, graph, "empty")[1]
                        skip = bool(empty and empty[4] <= EMPTY_ENOUGH)
                if skip:
                    log("full here, going to an empty spot first")
                elif not args.dry_run:
                    if await farm_here(dev):
                        idle = 0
                    else:
                        idle += 1
                        if idle >= 8:
                            log("8 spots in a row with nothing to build or upgrade: out of money? stopping")
                            break
                    world.add_view(pos, await screen_on_map(dev))
                world.visited.append(geo.local_m(world.origin, pos))
                used, spot = world.next_spot(pos, graph, args.mode)
                if spot is None:
                    log("no reachable spot left around here, stopping")
                    break
                score, goal, heading, dist, crowd, plants = spot
                log(f"[{used}] next spot towards {heading:.0f}°, {dist} m by road: "
                    f"~{crowd:.0f} buildings, {plants} low-level plants in its ring")
                pos = await walk(dev, graph, pos, goal, args.dry_run)
                if args.dry_run:
                    break
                await asyncio.sleep(CAMERA_SETTLE)
            except (asyncio.CancelledError, KeyboardInterrupt):
                raise
            except Exception as e:
                # Lost the phone (Wi-Fi/cable) or the game: GeoShim keeps the player on its last
                # point, so nothing moves meanwhile. Reconnect, stand still where it is, carry on.
                log(f"connection lost ({type(e).__name__}: {str(e).splitlines()[0][:160]})")
                while True:  # keep trying until the phone answers again; never give up
                    dev.close()
                    dev = await connect()
                    try:
                        pos = await dev.position()
                        await dev.move(pos, 0, -1)
                        break
                    except Exception as e2:
                        log(f"phone still not answering ({type(e2).__name__}), retrying in 5 s")
                        await asyncio.sleep(5)
                log("reconnected, carrying on from here")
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
    ap.add_argument("--mode", choices=("auto", "empty", "upgrade"), default="auto",
                    help="auto: empty spots first, then low-level plants (default)")
    ap.add_argument("--dry-run", action="store_true", help="read and plan only, move/touch nothing")
    ap.add_argument("--controller", help="web panel URL; walking then goes through it (set by the panel)")
    args = ap.parse_args()
    CONTROLLER = args.controller.rstrip("/") if args.controller else None
    try:
        asyncio.run(main(args))
    except KeyboardInterrupt:
        pass
