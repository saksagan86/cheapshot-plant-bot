"""Walking on real roads: OpenStreetMap road graph, A* routing and GeoShim-style stepping.

Movement copies GeoShim's controller (controller/server.mjs, routeTick): one fix about every 0.9 s,
each step = speed x elapsed time along the route, sent with speed and heading; never a jump.
"""
import heapq
import random
import json
import math
import os
import pickle

EARTH_M = 6371008.8
WALK_KMH = 20.0                 # typical speed (for estimates)
WALK_KMH_RANGE = (17.0, 23.0)   # like cycling: hold a speed for a while, then ease to another
TICK_SEC = 0.9


def distance_m(a, b):
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dp, dl = p2 - p1, math.radians(b[1] - a[1])
    x = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_M * math.atan2(math.sqrt(x), math.sqrt(max(0.0, 1 - x)))


def bearing(a, b):
    la, lb, d = math.radians(a[0]), math.radians(b[0]), math.radians(b[1] - a[1])
    y = math.sin(d) * math.cos(lb)
    x = math.cos(la) * math.sin(lb) - math.sin(la) * math.cos(lb) * math.cos(d)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def point_between(a, b, f):
    return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)  # fine for steps of a few metres


def offset(p, east_m, north_m):
    """Point east_m / north_m metres away from p (for short distances)."""
    lat = p[0] + north_m / 111320.0
    lon = p[1] + east_m / (111320.0 * math.cos(math.radians(p[0])))
    return (lat, lon)


def local_m(origin, p):
    """(east, north) metres of p relative to origin."""
    north = (p[0] - origin[0]) * 111320.0
    east = (p[1] - origin[1]) * 111320.0 * math.cos(math.radians(origin[0]))
    return east, north


class Walker:
    """Advances a position along a list of points, exactly like GeoShim's stepPosition()."""

    def __init__(self, start, points):
        self.pos = start
        self.points = list(points)
        self.index = 0

    @property
    def done(self):
        return self.index >= len(self.points)

    def step(self, metres):
        heading = -1.0
        while metres > 0 and not self.done:
            target = self.points[self.index]
            dist = distance_m(self.pos, target)
            if dist < 0.01:
                self.pos = target
                self.index += 1
                continue
            heading = bearing(self.pos, target)
            if dist <= metres:
                self.pos = target
                self.index += 1
                metres -= dist
            else:
                self.pos = point_between(self.pos, target, metres / dist)
                metres = 0
        return heading


class RoadGraph:
    """Walkable roads from an Overpass JSON export (ways with highway=*, plus their nodes)."""

    CELL_M = 100.0

    def __init__(self, osm_json):
        cache = osm_json + ".graph.pickle"
        if os.path.exists(cache) and os.path.getmtime(cache) >= os.path.getmtime(osm_json):
            with open(cache, "rb") as f:
                self.coords, self.adj = pickle.load(f)
        else:
            with open(osm_json) as f:
                elements = json.load(f)["elements"]
            nodes = {e["id"]: (e["lat"], e["lon"]) for e in elements if e["type"] == "node"}
            self.coords, self.adj = {}, {}
            for w in elements:
                if w["type"] != "way":
                    continue
                ids = [n for n in w["nodes"] if n in nodes]
                for a, b in zip(ids, ids[1:]):
                    d = distance_m(nodes[a], nodes[b])
                    self.adj.setdefault(a, []).append((b, d))
                    self.adj.setdefault(b, []).append((a, d))
                    self.coords[a], self.coords[b] = nodes[a], nodes[b]
            with open(cache, "wb") as f:
                pickle.dump((self.coords, self.adj), f)
        lat0 = next(iter(self.coords.values()))[0]
        self._lon_m = 111320.0 * math.cos(math.radians(lat0))
        self.cells = {}
        for n, (lat, lon) in self.coords.items():
            self.cells.setdefault(self._cell(lat, lon), []).append(n)

    def _cell(self, lat, lon):
        return int(lat * 111320.0 // self.CELL_M), int(lon * self._lon_m // self.CELL_M)

    def nearest(self, p, max_m=300.0, ok=None, max_checks=400):
        """Closest road node to p within max_m, or None. With ok, the closest whose coordinates
        pass ok((lat, lon)) (only the max_checks closest are tried)."""
        cy, cx = self._cell(*p)
        r = int(max_m // self.CELL_M) + 1
        found = []
        for dy in range(-r, r + 1):
            for dx in range(-r, r + 1):
                for n in self.cells.get((cy + dy, cx + dx), ()):
                    d = distance_m(p, self.coords[n])
                    if d < max_m:
                        found.append((d, n))
        if ok is None:
            return min(found)[1] if found else None
        found.sort()
        for _, n in found[:max_checks]:
            if ok(self.coords[n]):
                return n
        return None

    def route(self, start, goal, start_max_m=300.0, start_ok=None, start_node=None):
        """Road points from near start to near goal (A*), or None if unreachable.
        start_max_m: how far the first road point may be (the walker goes there in a straight
        line first, e.g. from a pier or terminal with no mapped road); start_ok can refuse
        a first point (e.g. one across water). start_node skips that search (already done)."""
        a = start_node if start_node is not None else self.nearest(start, start_max_m, start_ok)
        b = self.nearest(goal)
        if a is None or b is None:
            return None
        goal_xy = self.coords[b]
        g = {a: 0.0}
        prev = {}
        heap = [(distance_m(self.coords[a], goal_xy), a)]
        seen = set()
        while heap:
            _, n = heapq.heappop(heap)
            if n == b:
                path = [n]
                while path[-1] in prev:
                    path.append(prev[path[-1]])
                return [self.coords[x] for x in reversed(path)]
            if n in seen:
                continue
            seen.add(n)
            for m, d in self.adj.get(n, ()):
                nd = g[n] + d
                if nd < g.get(m, float("inf")):
                    g[m], prev[m] = nd, n
                    heapq.heappush(heap, (nd + distance_m(self.coords[m], goal_xy), m))
        return None


def path_length(points):
    return sum(distance_m(a, b) for a, b in zip(points, points[1:]))


def _maxspeed(tag):
    try:
        return float(str(tag).split(";")[0].split()[0])
    except (ValueError, IndexError):
        return None


def car_speed_range(tags):
    """(lo, hi) km/h a driver would do on a road like this: around the limit, never above it,
    motorways capped at 120."""
    hw = tags.get("highway", "")
    limit = _maxspeed(tags.get("maxspeed"))
    if hw == "motorway":   # asked for: 100-120 on motorways (lower only where the limit is lower)
        if limit and limit < 100:
            return limit - 15, limit
        return 100, 120
    if hw.endswith("_link"):
        return 45, 65
    if hw == "trunk":
        hi = min(limit or 80, 100)
        return hi - 15, hi
    if hw in ("primary", "secondary"):
        hi = limit or 50
        return max(20, hi - 10), hi
    if hw in ("tertiary", "unclassified"):
        hi = limit or 50
        return max(20, hi - 15), hi
    if hw == "residential":
        hi = limit or 30
        return max(15, hi - 10), hi
    return 10, 15   # living_street


class CarGraph:
    """Drivable roads (directed: one-way streets and motorway carriageways are respected), each
    edge with the speed range a driver would do there."""

    def __init__(self, osm_json):
        cache = osm_json + ".graph.pickle"
        if os.path.exists(cache) and os.path.getmtime(cache) >= os.path.getmtime(osm_json):
            with open(cache, "rb") as f:
                self.coords, self.adj = pickle.load(f)
        else:
            with open(osm_json) as f:
                elements = json.load(f)["elements"]
            nodes = {e["id"]: (e["lat"], e["lon"]) for e in elements if e["type"] == "node"}
            self.coords, self.adj = {}, {}
            for w in elements:
                if w["type"] != "way":
                    continue
                tags = w.get("tags", {})
                ids = [n for n in w["nodes"] if n in nodes]
                rng = car_speed_range(tags)
                oneway = tags.get("oneway")
                implied = tags.get("highway") in ("motorway", "motorway_link") or tags.get("junction") == "roundabout"
                forward = oneway != "-1"
                backward = oneway in ("no", "false", "0") or (oneway is None and not implied)
                if oneway == "-1":
                    forward, backward = False, True
                for a, b in zip(ids, ids[1:]):
                    d = distance_m(nodes[a], nodes[b])
                    if forward:
                        self.adj.setdefault(a, []).append((b, d, rng))
                    if backward:
                        self.adj.setdefault(b, []).append((a, d, rng))
                    self.coords[a], self.coords[b] = nodes[a], nodes[b]
            with open(cache, "wb") as f:
                pickle.dump((self.coords, self.adj), f)
        lat0 = next(iter(self.coords.values()))[0]
        self._lon_m = 111320.0 * math.cos(math.radians(lat0))
        self.cells = {}
        for n, (lat, lon) in self.coords.items():
            if n in self.adj:   # only nodes one can drive away from
                self.cells.setdefault((int(lat * 111320.0 // 100), int(lon * self._lon_m // 100)), []).append(n)

    def nearest(self, p, max_m=300.0):
        cy, cx = int(p[0] * 111320.0 // 100), int(p[1] * self._lon_m // 100)
        r = int(max_m // 100) + 1
        best, best_d = None, max_m
        for dy in range(-r, r + 1):
            for dx in range(-r, r + 1):
                for n in self.cells.get((cy + dy, cx + dx), ()):
                    d = distance_m(p, self.coords[n])
                    if d < best_d:
                        best, best_d = n, d
        return best

    def route(self, start, goal):
        """Fastest route: (points, ranges) where ranges[i] is the speed range from points[i] to
        points[i + 1], or None."""
        a, b = self.nearest(start), self.nearest(goal)
        if a is None or b is None:
            return None
        goal_xy = self.coords[b]
        top = 120 / 3.6
        g, prev, seen = {a: 0.0}, {}, set()
        heap = [(distance_m(self.coords[a], goal_xy) / top, a)]
        while heap:
            _, n = heapq.heappop(heap)
            if n == b:
                path, ranges = [n], []
                while path[-1] in prev:
                    p, rng = prev[path[-1]]
                    path.append(p)
                    ranges.append(rng)
                return [self.coords[x] for x in reversed(path)], list(reversed(ranges))
            if n in seen:
                continue
            seen.add(n)
            for m, d, rng in self.adj.get(n, ()):
                nd = g[n] + d / ((rng[0] + rng[1]) / 2 / 3.6)
                if nd < g.get(m, float("inf")):
                    g[m], prev[m] = nd, (n, rng)
                    heapq.heappush(heap, (nd + distance_m(self.coords[m], goal_xy) / top, m))
        return None


class Drive:
    """Driving along (points, ranges) like a person: a speed picked inside each road's range and
    held a while, accelerating <= 2 m/s2, braking <= 3 m/s2 ahead of slower roads, bends and
    the end of the route."""

    ACC, BRAKE = 2.0, 3.0

    def __init__(self, points, ranges, rng=random):
        self.points, self.ranges, self.rng = points, ranges, rng
        self.cum = [0.0]
        for a, b in zip(points, points[1:]):
            self.cum.append(self.cum[-1] + distance_m(a, b))
        self.total = self.cum[-1]
        self.s, self.v, self.seg = 0.0, 0.0, 0
        self.target, self.hold, self.target_range = None, 0.0, None
        # speed cap (m/s) at every inner point from the turn there
        self.turn_cap = [None] * len(points)
        for i in range(1, len(points) - 1):
            if self.cum[i] - self.cum[i - 1] < 0.5 or self.cum[i + 1] - self.cum[i] < 0.5:
                continue
            turn = abs((bearing(points[i], points[i + 1]) - bearing(points[i - 1], points[i]) + 180) % 360 - 180)
            if turn > 100:
                self.turn_cap[i] = 15 / 3.6
            elif turn > 50:
                self.turn_cap[i] = 25 / 3.6
            elif turn > 25:
                self.turn_cap[i] = 45 / 3.6

    @property
    def done(self):
        return self.s >= self.total - 0.5

    def _cap(self):
        """Fastest speed now that still allows braking for what comes in the next 400 m."""
        cap = math.sqrt(2 * self.BRAKE * max(0.0, self.total - self.s))
        i = self.seg + 1
        while i < len(self.points) and self.cum[i] - self.s < 400:
            d = max(0.0, self.cum[i] - self.s)
            limits = []
            if i < len(self.ranges):
                limits.append(self.ranges[i][1] / 3.6)
            if self.turn_cap[i]:
                limits.append(self.turn_cap[i])
            for lim in limits:
                cap = min(cap, math.sqrt(lim * lim + 2 * self.BRAKE * d))
            i += 1
        return cap

    def step(self, dt):
        """Advance dt seconds; returns (position, speed m/s, heading)."""
        while self.seg < len(self.ranges) - 1 and self.s >= self.cum[self.seg + 1]:
            self.seg += 1
        lo, hi = self.ranges[min(self.seg, len(self.ranges) - 1)]
        self.hold -= dt
        if self.target_range != (lo, hi) or self.hold <= 0:
            self.target = self.rng.uniform(lo, hi) / 3.6
            self.target_range = (lo, hi)
            self.hold = self.rng.uniform(15, 40)
        want = min(self.target, self._cap())
        if want > self.v:
            self.v = min(want, self.v + self.ACC * dt)
        else:
            self.v = max(want, self.v - self.BRAKE * dt)
        self.v = max(self.v, 1.5)   # always creep on, the end brakes it anyway
        self.s = min(self.total, self.s + self.v * dt)
        while self.seg < len(self.ranges) - 1 and self.s >= self.cum[self.seg + 1]:
            self.seg += 1
        a, b = self.points[self.seg], self.points[self.seg + 1]
        seglen = self.cum[self.seg + 1] - self.cum[self.seg]
        f = 0.0 if seglen <= 0 else min(1.0, (self.s - self.cum[self.seg]) / seglen)
        return point_between(a, b, f), self.v, bearing(a, b)


class Cruise:
    """Cycling-like speed: keep one speed for 20-60 s, then ease (<= 0.5 km/h per second) to a
    new random speed in the range and keep that one."""

    def __init__(self, lo=None, hi=None, rng=random):
        self.lo = WALK_KMH_RANGE[0] if lo is None else lo   # read at use: farm.py may change the range
        self.hi = WALK_KMH_RANGE[1] if hi is None else hi
        self.rng = rng
        self.kmh = rng.uniform(self.lo, self.hi)
        self.target = self.kmh
        self.hold = rng.uniform(20, 60)

    def step(self, dt):
        """Advance dt seconds; returns the speed in km/h."""
        self.hold -= dt
        if self.hold <= 0:
            self.target = self.rng.uniform(self.lo, self.hi)
            self.hold = self.rng.uniform(20, 60)
        delta = self.target - self.kmh
        self.kmh += max(-0.5 * dt, min(0.5 * dt, delta))
        return self.kmh
