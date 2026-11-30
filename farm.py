#!/usr/bin/env python3
"""Plant farm loop: pick a spot nearby, walk there on real roads, Capture all + Build all at
every stop, Upgrade all where there is enough work until nothing upgrades any more (buildings
maxed to 🗿), then on to the next spot.

Modes (how the next spot is picked):
  auto     most work, free places counting double: empty first, then low-level plants (default)
  empty    the emptiest circle nearby (most room for Build all)
  upgrade  the circle with the most low-level plants (🌵🌻🌹🌺🍄🌳🌲🎄) to push up to 🗿
🗿 and everything above it (mountains, castles) is left alone.

Walking copies GeoShim's route mode: small steps about every 0.9 s, never a jump.
Usage:  python3 farm.py [--mode auto|empty|upgrade]   (Ctrl+C stops; the player stays where it is)
        python3 farm.py --dry-run     (reads the screen and plans the next walk, moves/touches nothing)
"""
import argparse
import asyncio
import json
import math
import random
import os
import time
import urllib.request

import geo
import screen
from device import Device

HERE = os.path.dirname(os.path.abspath(__file__))
ROADS = os.path.join(HERE, "data", "rotterdam_roads.json")
CARS = os.path.join(HERE, "data", "rotterdam_car.json")   # car roads with speed limits (README)

RING_M = screen.RING_M   # ~150 m: Build all and Upgrade all work on everything inside this ring
STEP_DISTANCES = (60, 90, 120, 160, 200, 300, 450, 650)  # next circle centre (m, straight line); fully zoomed out the screen shows ~1.5 km
VISITED_M = 60           # never pick a spot this close to one already tried
START_MAX_M = 1500       # standing where no road is mapped (pier, port, field): go straight to a road up to this far
WALK_COST_M = 150        # 150 m more walking is worth one more free place in the ring
UNKNOWN_CROWDING = 9.0   # a circle not seen yet counts as about half full
MIN_WORK = 8             # auto: only stop where a circle has at least this much work (plants + free places)
EMPTY_ENOUGH = 5         # auto mode: the small circle holds ~15-18; at most this many = empty
MIN_PLANTS = 3           # upgrade mode: only walk to rings with at least this many low-level plants
FEW_PLANTS = 6           # upgrade mode: with fewer low-level plants here (mostly 🗿 and up)...
BETTER_BY = 5            # ...go on when a reachable circle has at least this many more
UPGRADE_EVERY = (3.0, 6.0)  # random seconds between Upgrade all presses: a human pace (1.5 s, ~40/min, got the game closed twice)
QUIET_SEC = 25           # no yellow bar seen for this long = everything here is maxed
MIN_STAY_SEC = 60        # low-level upgrades finish in a second or two, between two (slow) screenshots
SPOT_MAX_MIN = 30        # never stay longer than this at one spot
FEW_BARS = 2             # at most this many plants still upgrading for FEW_WINDOW_SEC...
FEW_WINDOW_SEC = 60      # ...after at least FEW_PEAK were going at once: leave the stragglers
FEW_PEAK = 5
FOREIGN_CHECK_SEC = 35   # after this long pressing Up!, compare upgrade bars with the plants here:
FOREIGN_SHARE = 0.3      # fewer bars than this share of the low-level plants = most aren't ours
FOREIGN_MIN_PLANTS = 6   # (faded plants of other players; without Capture all they never upgrade)
BUILD_CHECK_FREE = 6     # with this many free places or more, check that Build all filled them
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


def overlap(d, r=RING_M):
    """Share of a small circle covered by another one whose centre is d metres away."""
    if d >= 2 * r:
        return 0.0
    return (2 * r * r * math.acos(d / (2 * r)) - d / 2 * math.sqrt(4 * r * r - d * d)) / (math.pi * r * r)


class World:
    """What has been seen so far, in metres east/north of where the run started."""

    def __init__(self, origin):
        self.origin = origin
        # (east, north, buildings, plants): estimated buildings / low-level plants in a small
        # circle centred there, sampled every ~half circle over all the map seen so far
        self.samples = []
        self.visited = []    # (east, north) of spots done or rejected
        self.foreign = []    # (east, north) of circles whose plants did not upgrade: other players'
        self.last = None     # (pos, view, water mask) of the latest measured screenshot

    def add_view(self, pos, img):
        v = screen.view(img)
        if not v.measured:
            return  # player/scale not found: don't record a view with a guessed scale
        self.last = (pos, v, screen.water(img))
        pe, pn = geo.local_m(self.origin, pos)
        e0, n0, e1, n1 = v.visible_box_m()
        box = (pe + e0, pn + n0, pe + e1, pn + n1)
        self.samples = [o for o in self.samples
                        if not (box[0] <= o[0] <= box[2] and box[1] <= o[1] <= box[3])]
        occ, col = screen.coverage(img, v)
        full = full_coverage(v)
        step = max(6, v.ring_px // 4)  # half-resolution px
        r = v.ring_px // 2             # skip points whose circle runs off the map area
        for y in range(screen.MAP_TOP // 2 + r, screen.MAP_BOTTOM // 2 - r, step):
            for x in range(r, screen.SIZE[0] // 2 - r, step):
                de, dn = v.to_metres(2 * x, 2 * y)
                self.samples.append((pe + de, pn + dn,
                                     screen.CAPACITY * min(1.0, occ[y, x] / full),
                                     screen.CAPACITY * min(1.0, col[y, x] / full)))

    def _nearest(self, e, n):
        best, best_d = None, (RING_M / 3) ** 2
        for o in self.samples:
            d = (o[0] - e) ** 2 + (o[1] - n) ** 2
            if d < best_d:
                best, best_d = o, d
        return best

    def mark_full(self, pos):
        """After Build all at pos its circle is full: a circle centred near it shares that part,
        so it can hold at most what lies outside (two-circle overlap)."""
        pe, pn = geo.local_m(self.origin, pos)
        r = RING_M
        out = []
        for o in self.samples:
            d = math.hypot(o[0] - pe, o[1] - pn)
            if d < 2 * r:
                shared = overlap(d, r)
                full = screen.CAPACITY * shared + o[2] * (1 - shared)
                o = (o[0], o[1], max(o[2], full), o[3])
            out.append(o)
        self.samples = out

    def crowding(self, e, n):
        """Estimated buildings in a small circle centred at (e, n); unseen counts as half full."""
        o = self._nearest(e, n)
        return UNKNOWN_CROWDING if o is None else max(o[2], o[3])

    def plants_in(self, e, n):
        """Estimated low-level plants in a small circle centred at (e, n) (unseen: none). The
        part shared with a circle found to hold other players' plants doesn't count."""
        o = self._nearest(e, n)
        if o is None:
            return 0
        theirs = max((overlap(math.hypot(fe - e, fn - n)) for fe, fn in self.foreign), default=0.0)
        return round(o[3] * (1 - theirs))

    def mark_foreign(self, pos):
        """The low-level plants around pos did not upgrade: faded plants of other players."""
        self.foreign.append(geo.local_m(self.origin, pos))

    def crosses_water(self, a, b):
        """True if the straight line a -> b runs over water on the latest screenshot (~10 m of
        blue in a row: even a narrow harbour channel). Parts off the screen count as land."""
        if self.last is None:
            return False
        vpos, v, mask = self.last
        ae, an = geo.local_m(vpos, a)
        be, bn = geo.local_m(vpos, b)
        steps = max(2, int(math.hypot(be - ae, bn - an) // 5))
        run = 0
        for i in range(steps + 1):
            f = i / steps
            e, n = ae + (be - ae) * f, an + (bn - an) * f
            x = int((v.player[0] + e * v.px_per_m) // 2)
            y = int((v.player[1] - n * v.px_per_m) // 2)
            if 0 <= y < mask.shape[0] and 0 <= x < mask.shape[1] and mask[y, x]:
                run += 1
                if run >= 2:
                    return True
            else:
                run = 0
        return False

    def road_start(self, pos, graph):
        """Road node to start walking from: the closest one, or, standing where no road is
        mapped (port terminal, pier), the closest one reachable without crossing water."""
        node = graph.nearest(pos, max_m=40)
        if node is not None:
            return node
        return graph.nearest(pos, START_MAX_M, ok=lambda p: not self.crosses_water(pos, p))

    def next_spot(self, pos, graph, mode):
        """(mode used, (score, goal, heading, road metres, buildings, plants)) or (mode, None)."""
        pe, pn = geo.local_m(self.origin, pos)
        best = None
        start = self.road_start(pos, graph)
        if start is None:
            return mode, None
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
                route = graph.route(pos, graph.coords[node], start_node=start)
                if not route:
                    continue
                road_m = geo.distance_m(pos, route[0]) + geo.path_length(route)
                if road_m > 3 * dist + 60:  # the road goes far around (water, rails): skip
                    continue
                crowd, plants = self.crowding(e, n), self.plants_in(e, n)
                if mode == "empty":
                    score = crowd + road_m / WALK_COST_M
                elif mode == "auto":   # free places count double: empty first, then low-level plants
                    score = -work(crowd, plants) + road_m / WALK_COST_M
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
        "speedKmh": geo.WALK_KMH, "speedRange": list(geo.WALK_KMH_RANGE), "stopOnFinish": False})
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


def should_skip_for_plants(plants_here, best):
    """Upgrade mode: mostly 🗿 here and a circle with clearly more low-level plants within reach
    (best: World.next_spot's pick): go there first; this one gets its turn later."""
    return plants_here < FEW_PLANTS and best is not None and best[5] >= plants_here + BETTER_BY


def work(buildings, plants):
    """What one stop can do in a circle: free places to build (counted double, they come first)
    + low-level plants to upgrade."""
    return plants + 2 * max(0.0, screen.CAPACITY - buildings)


def full_coverage(v):
    """Share of a circle covered when it is full: emoji fill more of the grid when zoomed out
    (measured: ~0.8 at the widest zoom, ~0.2 at normal zoom)."""
    grid = v.px_per_m * screen.GRID_M
    return float(min(0.85, max(0.15, 0.85 * (36.0 / grid) ** 1.1)))


def here_counts(img):
    """(buildings, low-level plants) estimated in the small circle around the player."""
    v = screen.view(img)
    occ, col = screen.coverage(img, v)
    x, y = v.player[0] // 2, v.player[1] // 2
    full = full_coverage(v)
    return (round(screen.CAPACITY * min(1.0, occ[y, x] / full)),
            round(screen.CAPACITY * min(1.0, col[y, x] / full)))


async def walk(dev, graph, start, goal, dry_run, world=None):
    start_node = world.road_start(start, graph) if world else graph.nearest(start, START_MAX_M)
    points = graph.route(start, goal, start_node=start_node) if start_node is not None else None
    if not points:
        log("no road route found")
        return start
    off_road = geo.distance_m(start, points[0])
    if off_road > 40:
        log(f"no mapped road here: first {off_road:.0f} m straight over land to the nearest road")
    length = off_road + geo.path_length(points)
    lo, hi = geo.WALK_KMH_RANGE
    log(f"walking {length:.0f} m on roads (~{length / (geo.WALK_KMH / 3.6) / 60:.1f} min at {lo:.0f}-{hi:.0f} km/h)")
    if dry_run:
        return start
    if CONTROLLER:
        return await walk_via_panel(start, points)
    return await _walk_points(dev, start, points)


REOPEN = True            # --no-reopen: never open the game, also not after iOS killed it
REOPEN_MAX_PER_HOUR = 3
REOPEN_TRY_SEC = 180     # the jetsam report can come a little after the game is gone
GEOSHIM_SAME_M = 30
_last_on_map = time.time()   # when the plain map was last seen (epoch)
_reopens = []


async def reopen_after_ios_kill(dev):
    """Open Cheapshot again, only when iOS killed it (a jetsam report names it, e.g. its memory
    limit) and GeoShim still holds the location: the game then starts right where it was, never
    at the phone's real location. A game the user closed is left closed. Returns True if opened."""
    if not REOPEN:
        return False
    now = time.time()
    if sum(now - t < 3600 for t in _reopens) >= REOPEN_MAX_PER_HOUR:
        return False
    try:
        reason = await dev.ios_killed_game(_last_on_map - 60)
        if not reason:
            return False
        before = await dev.geoshim_status()
        await asyncio.sleep(3)
        after = await dev.geoshim_status()
    except Exception as e:
        log(f"could not check why the game closed ({type(e).__name__}), not reopening it")
        return False
    def holding(st):
        return bool(st.get("enabled") and st.get("has_coordinate") and st.get("serving"))
    if not (holding(before) and holding(after)) or geo.distance_m(
            (before["latitude"], before["longitude"]), (after["latitude"], after["longitude"])) > GEOSHIM_SAME_M:
        log(f"iOS closed Cheapshot ({reason}), but GeoShim isn't steadily holding the location: "
            "not reopening (the game could see the real location)")
        _reopens.append(now)   # don't keep checking every 30 s
        return False
    log(f"iOS closed Cheapshot ({reason}: memory limit) - reopening it; GeoShim still holds the same "
        "spot, so the game starts where it was")
    _reopens.append(now)
    await dev.open_game()
    await asyncio.sleep(20)
    try:
        if not holding(await dev.geoshim_status()):
            log("warning: GeoShim stopped holding the location after the game opened")
    except Exception:
        pass
    return True


async def screen_on_map(dev, wait_sec=120):
    """A screenshot of the plain map; waits (touching nothing) while a menu or popup is open.
    If the game is closed: when iOS killed it (memory), it is opened again at the same spot
    (reopen_after_ios_kill); otherwise the bot waits for the user to open it."""
    global _last_on_map
    t0 = time.monotonic()
    warned, checked, closed, chat_taps = False, 0.0, False, 0
    closed_at = 0.0
    while True:
        img = await dev.screenshot()
        if screen.on_map(img):
            _last_on_map = time.time()
            return img
        if screen.chat_open(img):
            # a press on the bubble got delayed (Wi-Fi) and became a long press: close the chat
            if chat_taps < 3:
                chat_taps += 1
                log("the chat field opened (bubble held too long) - tapping the map to close it")
                await asyncio.to_thread(dev.close_chat)
                await asyncio.sleep(2.0)
                continue
            if chat_taps == 3:
                chat_taps += 1
                log("the chat field does not close - waiting, touching nothing")
        if not warned:
            log("not on the map (menu/popup/locked?) - waiting, touching nothing")
            warned = True
        now = time.monotonic()
        if now - t0 > 10 and now - checked > 30:
            checked = now
            if not await dev.game_running():
                if not closed:
                    closed, closed_at = True, now
                if now - closed_at < REOPEN_TRY_SEC and await reopen_after_ios_kill(dev):
                    closed, warned, t0 = False, False, time.monotonic()
                    continue
                if closed_at == now:
                    log("Cheapshot is closed - waiting until you open it")
                t0 = time.monotonic()   # keep waiting, however long it takes
                await asyncio.sleep(3)
                continue
            if closed:
                log("Cheapshot is open again")
                closed = False
        if now - t0 > wait_sec:
            raise RuntimeError("the map did not come back for 2 minutes")
        await asyncio.sleep(3)


CENTRE_TOL_PX = 60   # player further than this from screen.DEFAULT_PLAYER = camera not following


async def map_view(dev, touch=True, tries=4):
    """A map screenshot on which the player is centred and the scale is found. When the camera
    is not on the player (the camera pin was off), it taps the profile bar at the bottom, which
    centres it. Banners ("Smart Move!") come and go, so it retries; returns the last shot."""
    told = False
    for _ in range(tries):
        img = await screen_on_map(dev)
        v = screen.view(img)
        cx, cy = screen.DEFAULT_PLAYER
        if v.measured and abs(v.player[0] - cx) <= CENTRE_TOL_PX and abs(v.player[1] - cy) <= CENTRE_TOL_PX:
            return img
        if not touch:
            return img
        if not told:
            where = f"at {v.player}" if v.measured else "not found"
            log(f"player {where}, not in the middle - tapping the profile bar to centre the camera")
            told = True
        await asyncio.to_thread(dev.recenter)
        await asyncio.sleep(4.0)   # let the camera finish sliding before anything is pressed
    log("could not centre the camera on the player - reading the screen as it is")
    return img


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


CAPTURE = False   # Capture all takes other players' faded buildings and they get a notification;
                  # off unless --capture is given


async def capture_and_build(dev):
    """At every stop: Build all (plant every free place); with --capture first Capture all (take
    over neglected, faded buildings of other players in the circle)."""
    if CAPTURE:
        await screen_on_map(dev)
        await asyncio.to_thread(dev.gesture, "capture")
        await asyncio.sleep(1.5)
    await screen_on_map(dev)
    await asyncio.to_thread(dev.gesture, "build")
    log("Capture all + Build all" if CAPTURE else "Build all")
    await asyncio.sleep(2.0)


ON_THE_WAY_EVERY = (1.8, 3.2)   # seconds between presses while moving
ON_THE_WAY_FREE = 4             # Build all only when the circle has at least this many free places


def next_on_the_way(last, free, since_build, rng=random, capture=None):
    """What to press next while moving: Capture all and Upgrade all take turns (now and then
    twice the same, like by hand); Build all slips in between when the circle has room.
    Without capture (the default) it is Upgrade all, with Build all in between."""
    if free >= ON_THE_WAY_FREE and since_build > 6:
        return "build"
    if not (CAPTURE if capture is None else capture):
        return "upgrade"
    if rng.random() < 0.2:
        return last if last in ("capture", "upgrade") else "upgrade"
    return "upgrade" if last == "capture" else "capture"


async def on_the_way(dev, stats):
    """While walking or driving: press Capture all / Upgrade all (and Build all where there is
    room) every ~2-3 s, only on the plain map. Screenshots (3-4 s each over Wi-Fi) run beside
    the pressing, so the pace isn't held up by them."""
    state = {"on_map": False, "seen": 0.0, "free": 0}
    warned = []

    def warn(e):
        if not warned:   # a lost screenshot/touch: the walk itself notices a real outage
            log(f"pressing on the way failed once ({type(e).__name__}), carrying on")
            warned.append(1)

    async def watch():
        while True:
            try:
                img = await dev.screenshot()
                state["on_map"] = screen.on_map(img)
                if state["on_map"] and screen.view(img).measured:
                    state["free"] = screen.CAPACITY - here_counts(img)[0]
                state["seen"] = time.monotonic()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                warn(e)
                await asyncio.sleep(2)

    watcher = asyncio.create_task(watch())
    last, last_build = None, 0.0
    try:
        while True:
            await asyncio.sleep(random.uniform(*ON_THE_WAY_EVERY))
            fresh = time.monotonic() - state["seen"] < 8.0
            if not (state["on_map"] and fresh):
                continue   # never press blind or over a menu/popup
            action = next_on_the_way(last, state["free"], time.monotonic() - last_build)
            try:
                await asyncio.to_thread(dev.gesture, action)
            except Exception as e:
                warn(e)
                continue
            last = action
            if action == "build":
                last_build = time.monotonic()
                state["free"] = 0   # filled; the next screenshot tells again
            stats["presses"] += 1
            stats[action] = stats.get(action, 0) + 1
    finally:
        watcher.cancel()


async def moving(dev, coro):
    """Run a walk/drive while pressing Capture/Build/Upgrade all on the way."""
    stats = {"presses": 0}
    presser = asyncio.create_task(on_the_way(dev, stats))
    try:
        return await coro
    finally:
        presser.cancel()
        try:
            await presser
        except (asyncio.CancelledError, Exception):
            pass
        if stats["presses"]:
            log(f"on the way: {stats.get('capture', 0)} Capture all, {stats.get('build', 0)} Build all, "
                f"{stats.get('upgrade', 0)} Upgrade all")


async def drive(dev, cars, start, dest):
    """Drive by car from start to (near) dest: the fastest roads, motorways included, at a
    driver's speeds (geo.Drive). Steps GeoShim directly, one fix about every 0.9 s; never a jump.
    Returns where it stopped."""
    found = cars.route(start, dest)
    if not found:
        log("no car route found, staying here")
        return start
    points, ranges = found
    points, ranges = [start] + points, [(15, 30)] + ranges   # pull out onto the road
    car = geo.Drive(points, ranges)
    mins = sum(geo.distance_m(a, b) / ((lo + hi) / 2 / 3.6) for (a, b), (lo, hi) in zip(zip(points, points[1:]), ranges)) / 60
    log(f"driving {car.total / 1000:.1f} km by car (~{mins:.0f} min)")
    last, pos, shown = time.monotonic(), start, -1
    while not car.done:
        await asyncio.sleep(geo.TICK_SEC)
        now = time.monotonic()
        dt = max(0.0, min(now - last, 2.0))
        last = now
        pos, v, course = car.step(dt)
        await dev.move(pos, v, course)
        km = int(car.s // 2000)
        if km != shown:  # a line every 2 km
            shown = km
            log(f"  {car.s / 1000:.1f}/{car.total / 1000:.1f} km, {v * 3.6:.0f} km/h")
    await dev.move(pos, 0, -1)
    log("arrived by car, back to cycling speed")
    return pos


def mostly_foreign(plants, peak, rng=None):
    """True when far fewer plants show an upgrade bar than there are low-level plants here."""
    return plants >= FOREIGN_MIN_PLANTS and peak < max(3, FOREIGN_SHARE * plants)


async def farm_here(dev, deadline=None, plants=0, result=None):
    """Upgrade all until no yellow bar shows up any more (Capture/Build all were done on arrival).

    Pressing and looking run side by side: a screenshot takes 3-4 s over Wi-Fi, so waiting for
    one after every press would slow the pressing down to one every ~6 s.
    """
    t0 = time.monotonic()
    state = {"presses": 0, "on_map": True, "seen_at": time.monotonic(), "done": False}

    async def press():
        while not state["done"]:
            fresh = time.monotonic() - state["seen_at"] < 8.0
            if state["on_map"] and fresh:  # never press blind or over a menu/popup
                await asyncio.to_thread(dev.gesture, "upgrade")
                state["presses"] += 1
            await asyncio.sleep(random.uniform(*UPGRADE_EVERY))

    presser = asyncio.create_task(press())
    busy, last_bar = 0, time.monotonic()
    peak, recent = 0, []   # most bars seen at once; (time, bars) of the last FEW_WINDOW_SEC
    try:
        while time.monotonic() - last_bar < QUIET_SEC or time.monotonic() - t0 < MIN_STAY_SEC:
            if time.monotonic() - t0 > SPOT_MAX_MIN * 60:
                log(f"still upgrading after {SPOT_MAX_MIN} min, moving on")
                break
            if deadline and time.monotonic() >= deadline:
                log("time to drive on")
                break
            if presser.done():
                presser.result()  # re-raises a lost connection
            img = await dev.screenshot()
            state["seen_at"] = time.monotonic()
            state["on_map"] = screen.on_map(img)
            if not state["on_map"]:
                # the game closed or a menu is open: no bars can show, so this time doesn't
                # count towards "done here"; wait for the map (re-opening the game if needed)
                await screen_on_map(dev)
                last_bar = time.monotonic()
                state["seen_at"] = time.monotonic()
                state["on_map"] = True
                continue
            # black/yellow upgrade bars (also drawn fully zoomed out), only those in our own
            # small circle: other players' circles on the screen don't count
            bars = screen.bars(img)  # (the orange glow is a boost, not an upgrade)
            v = screen.view(img)
            if v.measured:
                bars = v.in_ring(bars)
            now = time.monotonic()
            if bars:
                busy += 1
                last_bar = now
                peak = max(peak, len(bars))
            if now - t0 > FOREIGN_CHECK_SEC and state["presses"] >= 4 and mostly_foreign(plants, peak):
                log(f"only {peak} of ~{plants} low-level plants upgrade here: the rest are other players' "
                    "(faded; Capture all is off), moving on")
                if result is not None:
                    result["foreign"] = True
                break
            recent.append((now, len(bars)))
            recent = [(t, n) for t, n in recent if now - t <= FEW_WINDOW_SEC]
            # Almost everything is maxed and only one or two plants are still going up: not
            # worth half an hour for them, a fresh circle gives more.
            if (bars and peak >= FEW_PEAK and now - t0 > MIN_STAY_SEC
                    and recent[0][0] <= now - FEW_WINDOW_SEC + 5
                    and max(n for _, n in recent) <= FEW_BARS):
                log(f"only {max(n for _, n in recent)} plant(s) still upgrading here (was {peak}), moving on")
                break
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


HOME_LAST_LEG_M = 150   # the last bit from the nearest road to the home point, in a straight line


async def go_home(args):
    """Travel home on real roads and stand there: on foot/bike through the panel at the chosen
    speed range, or by car (geo.Drive speeds). Presses nothing. With --home-stop, then close
    Cheapshot and turn GeoShim off (through the panel, which closes the game first)."""
    home = args.go_home
    dev = await connect()
    try:
        pos = await dev.position()
        log(f"going home: {geo.distance_m(pos, home) / 1000:.1f} km in a straight line, by "
            + ("car" if args.travel == "car" else f"road at {geo.WALK_KMH_RANGE[0]:.0f}-{geo.WALK_KMH_RANGE[1]:.0f} km/h"))
        if args.travel == "car":
            pos = await drive(dev, geo.CarGraph(CARS), pos, home)
            geo.WALK_KMH_RANGE, geo.WALK_KMH = (8.0, 12.0), 10.0   # the last bit from the parking spot
        else:
            graph = geo.RoadGraph(ROADS)
            start_node = graph.nearest(pos, START_MAX_M)
            points = graph.route(pos, home, start_node=start_node) if start_node is not None else None
            if not points:
                log("no road route home found from here: staying put")
                return
            log(f"walking {geo.distance_m(pos, points[0]) + geo.path_length(points):.0f} m on roads")
            pos = await (walk_via_panel(pos, points) if CONTROLLER else _walk_points(dev, pos, points))
        left = geo.distance_m(pos, home)
        if 1.0 < left <= HOME_LAST_LEG_M:
            pos = await (walk_via_panel(pos, [home]) if CONTROLLER else _walk_points(dev, pos, [home]))
        elif left > HOME_LAST_LEG_M:
            log(f"the nearest road ends {left:.0f} m from home: stopping on the road")
        await dev.move(pos, 0, -1)
        log("home: standing still here")
        if args.home_stop:
            if CONTROLLER:
                await asyncio.to_thread(_panel, "/api/stop", {})
                log("closed Cheapshot and turned GeoShim off: the phone shows its real location again")
            else:
                log("--home-stop needs the panel: GeoShim stays on")
    finally:
        dev.close()


async def _walk_points(dev, start, points):
    """Step GeoShim along points at the walking speed range (without the panel)."""
    w = geo.Walker(start, points)
    cruise = geo.Cruise()
    last = time.monotonic()
    while not w.done:
        await asyncio.sleep(geo.TICK_SEC)
        now = time.monotonic()
        dt = max(0.0, min(now - last, 2.0))
        last = now
        speed = cruise.step(dt) / 3.6
        course = w.step(speed * dt)
        await dev.move(w.pos, speed, course if course >= 0 else -1)
    await dev.move(w.pos, 0, -1)
    return w.pos


async def main(args):
    if args.go_home:
        return await go_home(args)
    graph = geo.RoadGraph(ROADS)
    dev = await connect()
    pos = await dev.position()
    world = World(pos)
    idle = 0
    drive_at = None
    if args.drive_to:
        drive_at = time.monotonic() + args.drive_after_min * 60
        geo.CarGraph(CARS)   # build/check the car roads now, not after the farming
        log(f"will drive to {args.drive_to[0]:.5f}, {args.drive_to[1]:.5f} by car after ~{args.drive_after_min:.0f} min here")
    log(f"started, mode {args.mode}", "(dry run)" if args.dry_run else "")
    try:
        while True:
            try:
                img = (await ensure_zoom(dev) if AUTO_ZOOM and not args.dry_run
                       else await map_view(dev, touch=not args.dry_run))
                world.add_view(pos, img)
                if screen.view(img).measured:
                    here, plants_here = here_counts(img)
                else:  # player/scale not found on the screen: go by what was seen before
                    e, n = geo.local_m(world.origin, pos)
                    here, plants_here = round(world.crowding(e, n)), world.plants_in(e, n)
                here = max(here, plants_here)
                log(f"here: ~{here} buildings, ~{plants_here} low-level plants in the circle")
                # Don't spend time where there is little to do: in "empty" mode skip a full spot,
                # in "auto" skip a spot with little work when a circle with enough work is near.
                if not args.dry_run:
                    await capture_and_build(dev)   # at every stop, even when moving on right away
                    # A gesture can get lost (e.g. while the camera is still sliding): where there
                    # was room, check that the circle really filled up, else try again.
                    for attempt in range(2):
                        if here > screen.CAPACITY - BUILD_CHECK_FREE:
                            break
                        await asyncio.sleep(2.0)
                        after = await map_view(dev)
                        if not screen.view(after).measured:
                            break
                        now_here, now_plants = here_counts(after)
                        if now_here >= here + BUILD_CHECK_FREE // 2:
                            here, plants_here = max(now_here, now_plants), now_plants
                            break
                        log(f"Build all seems to have done nothing (~{now_here} buildings, was ~{here}) - trying again")
                        await capture_and_build(dev)
                skip = False
                if args.mode == "empty":
                    skip = here > EMPTY_ENOUGH
                elif args.mode == "auto" and work(here, plants_here) < MIN_WORK:
                    used, best = world.next_spot(pos, graph, "auto")
                    skip = bool(best and work(best[4], best[5]) >= MIN_WORK)
                elif args.mode == "upgrade":
                    skip = should_skip_for_plants(plants_here, world.next_spot(pos, graph, "upgrade")[1])
                if skip:
                    if args.mode == "upgrade":
                        log(f"only ~{plants_here} low-level plants here (the rest 🗿 and up): "
                            "a circle with more comes first, moving on")
                    else:
                        log(f"little to do here (work ~{work(here, plants_here):.0f}), moving on")
                elif not args.dry_run:
                    outcome = {}
                    if await farm_here(dev, drive_at, plants_here, outcome):
                        idle = 0
                    else:
                        idle += 1
                        if idle >= 8:
                            log("8 spots in a row with nothing to build or upgrade: out of money? stopping")
                            break
                    world.add_view(pos, await map_view(dev))
                    if outcome.get("foreign"):
                        world.mark_foreign(pos)
                world.visited.append(geo.local_m(world.origin, pos))
                if not args.dry_run:
                    world.mark_full(pos)   # Build all just filled this circle, whatever the screen says
                if drive_at and time.monotonic() >= drive_at and not args.dry_run:
                    # once: drive to the place asked for, then farm there as usual
                    pos = await moving(dev, drive(dev, geo.CarGraph(CARS), pos, args.drive_to))
                    drive_at = None
                    if args.stop_after_drive:
                        log("arrived, stopping here as asked (the player stays on this spot)")
                        break
                    world = World(pos)
                    await asyncio.sleep(CAMERA_SETTLE)
                    continue
                used, spot = world.next_spot(pos, graph, args.mode)
                if spot is None:
                    if graph.nearest(pos, max_m=500) is None:
                        log("no roads known within 500 m: this place is probably outside the road data "
                            "(data/rotterdam_roads.json, see README), stopping")
                    else:
                        log("no reachable spot left around here, stopping")
                    break
                score, goal, heading, dist, crowd, plants = spot
                log(f"[{used}] next spot towards {heading:.0f}°, {dist} m by road: "
                    f"~{crowd:.0f} buildings, ~{plants} low-level plants, work ~{work(crowd, plants):.0f}")
                walking = walk(dev, graph, pos, goal, args.dry_run, world)
                pos = await (walking if args.dry_run else moving(dev, walking))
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
    ap.add_argument("--speed-min", type=float, help="walking speed range, km/h (default 17)")
    ap.add_argument("--speed-max", type=float, help="walking speed range, km/h (default 23)")
    ap.add_argument("--drive-to", type=lambda s: tuple(float(x) for x in s.split(",")),
                    help="LAT,LON: once, drive there by car (motorways ~100-120, town ~50 km/h), "
                         "then farm there at cycling speed")
    ap.add_argument("--drive-after-min", type=float, default=10.0,
                    help="farm this many minutes before driving off (default 10)")
    ap.add_argument("--no-reopen", action="store_true",
                    help="never open the game, also not after iOS closed it for memory")
    ap.add_argument("--capture", action="store_true",
                    help="also press Capture all (takes other players' faded buildings; they are notified)")
    ap.add_argument("--stop-after-drive", action="store_true",
                    help="after the drive, stop there instead of farming (e.g. to visit home)")
    ap.add_argument("--go-home", type=lambda s: tuple(float(x) for x in s.split(",")),
                    help="LAT,LON: only travel there on roads and stand still (no farming)")
    ap.add_argument("--travel", choices=("road", "car"), default="road",
                    help="--go-home: road = at the --speed-min/max range, car = car roads and speeds")
    ap.add_argument("--home-stop", action="store_true",
                    help="--go-home: when there, close Cheapshot and turn GeoShim off (needs the panel)")
    args = ap.parse_args()
    if args.speed_min and args.speed_max and 1 <= args.speed_min <= args.speed_max <= 60:
        geo.WALK_KMH_RANGE = (args.speed_min, args.speed_max)
        geo.WALK_KMH = (args.speed_min + args.speed_max) / 2
    CONTROLLER = args.controller.rstrip("/") if args.controller else None
    CAPTURE = args.capture
    REOPEN = not args.no_reopen
    try:
        asyncio.run(main(args))
    except KeyboardInterrupt:
        pass
