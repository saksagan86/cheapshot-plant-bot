#!/usr/bin/env python3
"""Treasure scan: look at many places in Cheapshot and list the ones with capturable
(faded) high-level buildings - castles and up.

For each place the game's own share link (csx://location?lat=..&lng=..) is opened on the phone,
which moves only the map view (the player and GeoShim stay where they are). Set the game to its
farthest zoom once: it keeps that zoom from link to link, and one screen then shows ~1.4 x 2.5 km.
When the map has settled, the buildings it knows (images/scan/*.png: castle, Japanese castle,
Acropolis...) are found on the screenshot. A capturable building is drawn faded: an active
player's castle is drawn at full brightness, a capturable one at ~74 % (active ones
measured >= 90 %, also under a neighbour's red glow). Places with faded ones are saved with a
marked screenshot to logs/scan/<run>/ (report.html lists them with their links).

Nothing is tapped. The game is never started: while it is closed (or the phone is locked) the
scan waits.

    python scan.py --links-file links.txt          # any text holding csx:// links or "lat,lng"
    python scan.py --area 55.91,-4.43 --radius-km 5  # a grid of screens around a point
    python scan.py --world EU --min-pop 5000          # every town of a continent, biggest first

World scan ("probe and follow"): towns and villages from GeoNames (data/cities1000.txt, every
place with 1000+ people; see README), biggest first. Each town is probed with a few screens (1 for
a town, 5 for a city of 100,000+, 9 for 500,000+). A player who quit leaves a big field of faded cheap
buildings (stone heads, mountains: images/scan/hint/) with the valuable ones somewhere in it, so a
screen with many faded ones (ABANDONED) is followed: its neighbours are scanned, and theirs while
the faded field goes on, before the next town. Screens are snapped to a world grid so nothing is
scanned twice, and every scanned screen (and the follow queue) is remembered in logs/scan/world/:
stopping and starting again carries on where it stopped. Its hits pile up there (report.html).

Holiday spots (--world HOLIDAY, or EU+HOLIDAY for Europe first): tourists build high in their hotel
and leave after the summer. Every screen with MIN_HOTELS+ hotels or resorts (OpenStreetMap, saved
in data/hotels/ by --fetch-hotels) is scanned, Turkey, Egypt and Greece first; faded fields found
there are followed like in a town.
"""
import argparse
import collections
import asyncio
import csv
import glob
import html
import math
import os
import re
import signal
import subprocess
import time
import urllib.parse
import urllib.request

import cv2
import numpy as np
from pymobiledevice3.lockdown import create_using_usbmux
from pymobiledevice3.services.screenshot import ScreenshotService

import device
import screen

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATES = os.path.join(HERE, "images", "scan")
LEVELS = {"fuji": "110", "castle": "120", "jcastle": "130", "acropolis": "140", "tokyotower": "150"}   # what the user told us
# Sale price of the cheapest one of each (user: Japanese mountain 1.1 B, castle 8 B, stone castle
# 130 B); acropolis and Tokyo tower are guesses above that. The report is sorted by this.
VALUE = {"fuji": 1.1e9, "castle": 8e9, "jcastle": 130e9, "acropolis": 300e9, "tokyotower": 1e12}
# Cheap buildings that show where a player quit (stone head 80-89, pointy mountain 90-100, snowy
# mountain 100-109) and the Japanese mountain (110). Matched in colour (in grey, pine trees look like
# mountains: they score up to 0.73, the real ones 0.79+); "<type>_faded.png" is a faded picture of
# the same type. Faded = dimmer than this share of the active picture: measured snowy 177 vs 217,
# brown 167 vs 192; in Scotland's abandoned base 300-480 of them per screen, in active cities <= 15.
HINTS = os.path.join(TEMPLATES, "hint")
HINT_MATCH = 0.76
HINT_FADED = {"moai": 0.88, "mountain": 0.9, "snowy": 0.9, "fuji": 0.88}
TREE_GREEN = 0.3      # share of green in a hint's middle: lit Christmas trees 0.5-0.85, real mountains 0-0.08
ABANDONED = 25        # faded cheap buildings on one screen = a player quit here: follow it
FUJI_MIN = 3          # faded Japanese mountains on a screen to list it (a single one can be a mismatch)
FOLLOW_CAP = 400      # screens followed per town at most
WORLD_DIR = os.path.join(HERE, "logs", "scan", "world")
CITIES = os.path.join(HERE, "data", "cities1000.txt")
COUNTRIES = os.path.join(HERE, "data", "countryInfo.txt")
CONTINENTS = ("EU", "NA", "SA", "AS", "AF", "OC")
HOTELS = os.path.join(HERE, "data", "hotels")
# where Russian and British tourists go first, then the rest of the Mediterranean
HOLIDAY_COUNTRIES = ("TR", "EG", "GR", "CY", "BG", "AL", "ME", "HR", "MT", "PT", "ES", "IT")
MIN_HOTELS = 3        # hotels on a screen to scan it (3+: ~5,300 screens in those countries, 1+: ~24,000)
OVERPASS = ("https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter")
MATCH = 0.62          # template match score for "this is that building"
FADED = 0.85
MIN_CONTRAST = 0.4      # a building has edges: flat map (park, river) matched by shape alone has far
                        # less (seen 0.26 at a false headstone; real ones 0.41 and up, faded castles ~0.6)
NOT_A_BUILDING = 0.55   # darker than this = a similar shape on the dark map, not a building (seen: 0.19)
SCREEN_KM = (1.2, 2.2)  # grid step east-west / north-south: one far-zoom screen, a little overlap
TOP, BOTTOM = 140, 1600   # map area of the screenshot (below the HUD, above the profile bar)
SETTLE_MIN, SETTLE_MAX = 2.5, 15.0


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def load_templates():
    out = {}
    for path in sorted(glob.glob(os.path.join(TEMPLATES, "*.png"))):
        name = os.path.splitext(os.path.basename(path))[0]
        bgr = cv2.imread(path)
        g = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        mask = g > 120                      # the building itself, not the dark map around it
        out[name] = (g, mask, float(np.percentile(bgr.max(axis=2)[mask], 80)))
    return out


def find_buildings(img, templates):
    """[(name, x, y, brightness, faded)] for every known building on the screenshot."""
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    # brightness = the brightest colour channel: a faded building is dimmer in all of them, while
    # one lit by a neighbour's red glow (Statue of Liberty torches) stays bright in red
    v_img = img.max(axis=2)
    found = []
    for name, (t, mask, vivid) in templates.items():
        r = cv2.matchTemplate(g, t, cv2.TM_CCOEFF_NORMED)
        r[:TOP] = 0
        r[BOTTOM - t.shape[0]:] = 0
        ys, xs = np.where(r > MATCH)
        taken = []
        for y, x in sorted(zip(ys, xs), key=lambda p: -r[p]):
            if any(abs(x - a) < 16 and abs(y - b) < 16 for a, b in taken):
                continue
            cx, cy = x + t.shape[1] // 2, y + t.shape[0] // 2
            if screen._in_panel(cx, cy):
                continue
            v = float(np.percentile(v_img[y:y + t.shape[0], x:x + t.shape[1]][mask], 80))
            if v < NOT_A_BUILDING * vivid or g[y:y + t.shape[0], x:x + t.shape[1]].std() < MIN_CONTRAST * t.std():
                continue
            taken.append((x, y))
            found.append((name, int(cx), int(cy), v, v < FADED * vivid))
    return found


def load_hints():
    out = {}
    for path in sorted(glob.glob(os.path.join(HINTS, "*.png"))):
        out[os.path.splitext(os.path.basename(path))[0]] = cv2.imread(path)
    vivid = {}
    for name, bgr in out.items():
        if "_" not in name:
            g = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
            vivid[name] = float(np.percentile(bgr.max(axis=2)[g > 90], 80))
    return {name: (bgr, name.split("_")[0], vivid[name.split("_")[0]]) for name, bgr in out.items()}


def is_tree(patch):
    """True for a (Christmas) pine tree: green where a mountain is white, gray or brown. The trees
    are pointy too and match the mountain and Japanese mountain pictures."""
    h, w = patch.shape[:2]
    hsv = cv2.cvtColor(patch[h // 4:h * 11 // 20, w // 3:2 * w // 3], cv2.COLOR_BGR2HSV)
    lit = hsv[..., 2] > 70
    green = lit & (hsv[..., 0] >= 35) & (hsv[..., 0] <= 90) & (hsv[..., 1] > 70)
    return green.sum() > TREE_GREEN * max(lit.sum(), 1)


def find_hints(img, hints):
    """[(type, x, y, brightness, faded)] for the cheap buildings and Japanese mountains on the screenshot."""
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    v_img = img.max(axis=2)
    cands = []
    for name, (t, kind, vivid) in hints.items():
        r = cv2.matchTemplate(img, t, cv2.TM_CCOEFF_NORMED)
        r[:TOP] = 0
        r[BOTTOM - t.shape[0]:] = 0
        ys, xs = np.where(r >= HINT_MATCH)
        cands += [(float(r[y, x]), name, x, y) for y, x in zip(ys, xs)]
    cands.sort(reverse=True)     # best match first: each spot gets the type that fits it best
    taken, found = [], []
    for _, name, x, y in cands:
        t, kind, vivid = hints[name]
        h, w = t.shape[:2]
        cx, cy = x + w // 2, y + h // 2
        if any(abs(cx - a) < 16 and abs(cy - b) < 16 for a, b in taken) or screen._in_panel(cx, cy):
            continue
        tg = cv2.cvtColor(t, cv2.COLOR_BGR2GRAY)
        if g[y:y + h, x:x + w].std() < MIN_CONTRAST * tg.std():
            continue
        if is_tree(img[y:y + h, x:x + w]):
            continue
        taken.append((cx, cy))
        v = float(np.percentile(v_img[y:y + h, x:x + w][tg > 90], 80))
        found.append((kind, int(cx), int(cy), v, v < HINT_FADED[kind] * vivid))
    return found


def places_from_text(text):
    """csx:// links and plain "lat,lng" pairs in any text, in order."""
    out = []
    for m in re.finditer(r"lat=(-?\d+(?:\.\d+)?)&lng=(-?\d+(?:\.\d+)?)|(-?\d{1,2}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)", text):
        lat, lng = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        out.append((float(lat), float(lng)))
    return out


def grid(lat, lng, radius_km):
    """Screen centres covering a circle, nearest first."""
    dx, dy = SCREEN_KM
    n = int(radius_km / min(dx, dy)) + 1
    pts = []
    for j in range(-n, n + 1):
        for i in range(-n, n + 1):
            e, nn = i * dx, j * dy
            if math.hypot(e, nn) <= radius_km + 0.5 * dx:
                pts.append((math.hypot(e, nn), lat + nn / 110.574, lng + e / (111.320 * math.cos(math.radians(lat)))))
    return [(a, b) for _, a, b in sorted(pts)]


def cell(lat, lng):
    """The world-grid screen a point falls in: (row, column)."""
    row = round(lat / (SCREEN_KM[1] / 110.574))
    rlat = row * SCREEN_KM[1] / 110.574
    return row, round(lng / (SCREEN_KM[0] / (111.320 * max(0.05, math.cos(math.radians(rlat))))))


def cell_centre(row, col):
    lat = row * SCREEN_KM[1] / 110.574
    return lat, col * SCREEN_KM[0] / (111.320 * max(0.05, math.cos(math.radians(lat))))


def offset(lat, lng, north_km, east_km):
    return lat + north_km / 110.574, lng + east_km / (111.320 * max(0.05, math.cos(math.radians(lat))))


COVER = {"probe": None, "quarter": (2, 2), "half": (2, 1), "full": (1, 1)}
COVER_POP = 100000    # towns this big get --cover; smaller ones keep their single centre screen


def city_radius(pop):
    """Rough radius of a city in km: 100k ~3 km, 500k ~6 km, Milan (1.4M) ~10 km, capped at 15."""
    return min(15.0, 3 * (pop / 1e5) ** 0.45)


def probes(lat, lng, pop, cover="probe"):
    """Screens to look at first in a town: its centre, and around it for bigger places. With cover
    (towns of COVER_POP+) a lattice over the whole city: every 4th screen (quarter), every 2nd in a
    staggered checkerboard (half: a faded field wider than ~1.5 km is always hit) or every screen."""
    if COVER.get(cover) and pop >= COVER_POP:
        sx, sy = COVER[cover]
        r, (dx, dy) = city_radius(pop), SCREEN_KM
        out = [cell(lat, lng)]
        rings = sorted((math.hypot(e, n), n, e)
                       for j in range(-int(r / dy) - 1, int(r / dy) + 2)
                       for i in range(-int(r / dx) - 1, int(r / dx) + 2)
                       for n, e in [(j * sy * dy, (i + (0.5 if sx > 1 and j % 2 else 0)) * sx * dx)])
        for d, n, e in rings:                 # centre outwards
            k = cell(*offset(lat, lng, n, e))
            if d <= r and k not in out:
                out.append(k)
        return out
    pts = [(lat, lng)]
    # an abandoned field is several km across (Scotland's ~5 km), so a few screens find it
    rings = [] if pop < 100000 else [(2.5, 4)] if pop < 500000 else [(3.5, 8)]
    for r, n in rings:
        for i in range(n):
            a = 2 * math.pi * i / n
            pts.append(offset(lat, lng, r * math.cos(a), r * math.sin(a)))
    out = []
    for p in pts:
        k = cell(*p)
        if k not in out:
            out.append(k)
    return out


def world_towns(region, min_pop, countries, skip=(), cover="probe"):
    """[(name, probe cells)] biggest place first (none in the skip countries)."""
    for path in (CITIES, COUNTRIES):
        if not os.path.exists(path):
            raise SystemExit(f"{path} is missing: download it from GeoNames first (see README, Treasure scan)")
    continent = {}
    with open(COUNTRIES, encoding="utf8") as f:
        for line in f:
            if not line.startswith("#"):
                c = line.rstrip("\n").split("\t")
                continent[c[0]] = c[8]
    wanted = {c.strip().upper() for c in countries.split(",")} if countries else None
    towns = []
    with open(CITIES, encoding="utf8") as f:
        for line in f:
            c = line.split("\t")
            pop = int(c[14] or 0)
            if pop < min_pop:
                continue
            if (wanted is not None and c[8] not in wanted) or c[8] in skip:
                continue
            if wanted is None and region != "ALL" and continent.get(c[8]) != region:
                continue
            towns.append((pop, float(c[4]), float(c[5]), c[1], c[8]))
    towns.sort(reverse=True)
    return [(f"{name} ({cc})", probes(lat, lng, pop, cover)) for pop, lat, lng, name, cc in towns]


def fetch_hotels(countries):
    """Download the hotels and resorts of each country from OpenStreetMap into data/hotels/<CC>.csv."""
    os.makedirs(HOTELS, exist_ok=True)
    for cc in countries:
        q = (f'[out:csv(::lat,::lon;false)][timeout:300];area["ISO3166-1"="{cc}"][admin_level=2]->.a;'
             'nwr[tourism~"^(hotel|resort)$"](area.a);out center;')
        for attempt in range(8):
            url = OVERPASS[attempt % len(OVERPASS)]
            try:
                req = urllib.request.Request(url, urllib.parse.urlencode({"data": q}).encode(),
                                             {"User-Agent": "cheapshot-plant-bot"})
                text = urllib.request.urlopen(req, timeout=330).read().decode()
            except OSError as e:
                text = str(e)
            if text[:1].isdigit():
                with open(os.path.join(HOTELS, cc + ".csv"), "w") as f:
                    f.write(text)
                log(f"{cc}: {text.count(chr(10))} hotels")
                break
            log(f"{cc}: OpenStreetMap is busy ({text.strip()[:60]}), trying again")
            time.sleep(15)
        else:
            raise SystemExit(f"{cc}: could not download the hotels, try again later")


def holiday_spots(min_hotels, countries, skip=()):
    """[(name, cells)] for screens with min_hotels+ hotels, grouped by the nearest town, the busiest
    spot of each country first (countries in HOLIDAY_COUNTRIES order)."""
    wanted = [c.strip().upper() for c in countries.split(",")] if countries else HOLIDAY_COUNTRIES
    wanted = [cc for cc in wanted if cc not in skip]
    missing = [cc for cc in wanted if not os.path.exists(os.path.join(HOTELS, cc + ".csv"))]
    if missing:
        raise SystemExit(f"no hotel list for {','.join(missing)}: run  python3 scan.py --fetch-hotels  first")
    near = collections.defaultdict(list)          # (lat, lng) rounded -> [(name, cc, lat, lng)]
    if os.path.exists(CITIES):
        with open(CITIES, encoding="utf8") as f:
            for line in f:
                c = line.split("\t")
                if c[8] in wanted:
                    la, ln = float(c[4]), float(c[5])
                    near[(round(la), round(ln))].append((c[1], la, ln))

    def town(la, ln, cc):
        best = min((p for dx in (-1, 0, 1) for dy in (-1, 0, 1) for p in near[(round(la) + dx, round(ln) + dy)]),
                   key=lambda p: (p[1] - la) ** 2 + ((p[2] - ln) * math.cos(math.radians(la))) ** 2, default=None)
        return f"{best[0] if best else f'{la:.2f},{ln:.2f}'} hotels ({cc})"

    out = []
    for cc in wanted:
        hotels = collections.Counter()
        with open(os.path.join(HOTELS, cc + ".csv")) as f:
            for line in f:
                p = line.split("\t")
                try:
                    hotels[cell(float(p[0]), float(p[1]))] += 1
                except (ValueError, IndexError):
                    pass
        spots = collections.defaultdict(list)
        for key, n in hotels.most_common():
            if n >= min_hotels:
                spots[town(*cell_centre(*key), cc)].append((n, key))
        out += [(name, [k for _, k in cells])
                for name, cells in sorted(spots.items(), key=lambda s: -sum(n for n, _ in s[1]))]
    return out


class WorldPlan:
    """Which screen next: screens around an abandoned field first, then the next town's probes."""

    def __init__(self, towns, visited, follow_file, skip=()):
        self.towns, self.visited, self.follow_file = towns, visited, follow_file
        self.ti, self.pending, self.town = 0, [], ""
        self.follow, self.queued, self.trail = collections.deque(), set(), collections.Counter()
        if os.path.exists(follow_file):
            with open(follow_file) as f:
                for line in f:
                    row, col, name = line.rstrip("\n").split(",", 2)
                    if not any(name.endswith(f"({cc})") for cc in skip):   # a field of a skipped country
                        self._queue((int(row), int(col)), name)

    def _queue(self, key, name):
        if key not in self.visited and key not in self.queued:
            self.queued.add(key)
            self.follow.append((key, name))

    def _save(self):
        with open(self.follow_file, "w") as f:
            f.writelines(f"{k[0]},{k[1]},{n}\n" for k, n in self.follow)

    def next(self):
        """(cell, town name, "follow" / "probe") or None when every town is done."""
        while self.follow:
            key, name = self.follow.popleft()
            self.queued.discard(key)
            self._save()
            if key not in self.visited:
                self.trail[name] += 1
                return key, name, "follow"
        while True:
            while self.pending:
                key = self.pending.pop(0)
                if key not in self.visited:
                    return key, self.town, "probe"
            if self.ti >= len(self.towns):
                return None
            self.town, self.pending = self.towns[self.ti]
            self.pending = list(self.pending)
            self.ti += 1

    def done(self, key, name, abandoned):
        """A screen was scanned; abandoned = it shows a faded field, so look at its neighbours."""
        self.visited.add(key)
        if abandoned and self.trail[name] < FOLLOW_CAP:
            lat, lng = cell_centre(*key)
            for dn in (-1, 0, 1):
                for de in (-1, 0, 1):
                    if dn or de:
                        self._queue(cell(*offset(lat, lng, dn * SCREEN_KM[1], de * SCREEN_KM[0])), name)
            self._save()


def link(lat, lng):
    return f"csx://location?lat={lat:.6f}&lng={lng:.6f}"


def ssh(command):
    return subprocess.run(device.SSH + [command], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True, timeout=20)


LOCKED = ("/usr/bin/python3 -c \"import ctypes;c=ctypes.CDLL(None);t=ctypes.c_int();s=ctypes.c_uint64();"
          "c.notify_register_check(b'com.apple.springboard.lockstate',ctypes.byref(t));"
          "c.notify_get_state(t,ctypes.byref(s));print(s.value)\"")


def phone_ready():
    """None when the game runs and the phone is unlocked, else why not."""
    if ssh(f"{device.KILLALL} -0 {device.GAME_PROCESS}").returncode != 0:
        return "Cheapshot is closed"
    if ssh(LOCKED).stdout.strip() not in ("", "0"):
        return "the phone is locked"
    return None


class Shots:
    """Screenshots from the phone; reconnects when the connection drops (it does after a minute idle)."""

    async def __aenter__(self):
        self.svc = None
        await self._connect()
        return self

    async def _connect(self):
        if self.svc:
            try:
                await self.svc.__aexit__(None, None, None)
            except Exception:
                pass
            self.svc = None
        lockdown = await create_using_usbmux(serial=await device.farm_phone_udid())
        self.svc = ScreenshotService(lockdown)
        await self.svc.__aenter__()

    async def take_screenshot(self):
        for attempt in range(4):
            try:
                return await self.svc.take_screenshot()
            except Exception as e:
                if attempt == 3:
                    raise
                log(f"phone connection lost ({type(e).__name__}) - reconnecting")
                await asyncio.sleep(3 * (attempt + 1))
                try:
                    await self._connect()
                except Exception as e2:
                    log(f"reconnect failed: {type(e2).__name__}")

    async def __aexit__(self, *exc):
        try:
            await self.svc.__aexit__(*exc)
        except Exception:
            pass


async def settled(shots, t0):
    prev, still = None, 0
    while True:
        img = cv2.imdecode(np.frombuffer(await shots.take_screenshot(), np.uint8), cv2.IMREAD_COLOR)
        if prev is not None and float(np.abs(img.astype(np.int16) - prev).mean()) < 0.05:
            still += 1
            if still >= 2 and time.time() - t0 >= SETTLE_MIN:
                return img
        else:
            still = 0
        if time.time() - t0 > SETTLE_MAX:
            return img
        prev = img.astype(np.int16)


LIGHT_BG = np.array([192, 211, 217])   # BGR of the light ("white") map style's land


def light_map(img):
    """True when Cheapshot shows its light map style: the pictures and the faded test are made
    for the dark one (on the light one faded and active castles are too close to tell apart)."""
    a = img[TOP:BOTTOM].astype(np.int16)
    return (a.max(axis=2) < 60).mean() < 0.06 and (np.abs(a - LIGHT_BG).sum(axis=2) < 45).mean() > 0.12


def worth(h):
    """What a hit's faded buildings sell for, at least (VALUE of each)."""
    m = re.search(r"faded ([^(;]*)", h["summary"])
    return sum(int(n) * VALUE.get(k, 0) for n, k in re.findall(r"(\d+) (\w+)", m.group(1))) if m else 0


def money(x):
    return f"{x / 1e12:.1f} T" if x >= 1e12 else f"{x / 1e9:.1f} B"


def report(run_dir, hits):
    rows = []
    for h in sorted(hits, key=worth, reverse=True):   # most money first
        rows.append(f"<tr><td>{h['n']}</td><td><b>~{money(worth(h))}</b> "
                    f"<a href=\"{html.escape(h['link'])}\">{html.escape(h['link'])}</a>"
                    f"<br>{html.escape(h['summary'])}</td><td><a href=\"{h['image']}\"><img src=\"{h['image']}\" width=\"240\"></a></td></tr>")
    with open(os.path.join(run_dir, "report.html"), "w") as f:
        f.write("<!doctype html><meta charset=utf-8><title>Treasure scan</title>"
                "<style>body{font:14px system-ui;background:#111;color:#eee}a{color:#8cf}td{padding:6px;vertical-align:top}</style>"
                f"<h2>{len(hits)} places with faded high-level buildings (most money first)</h2><table>{''.join(rows)}</table>")


async def main(args):
    templates, hints = load_templates(), load_hints()
    world = bool(args.world)
    visited_file = os.path.join(WORLD_DIR, "visited.txt")
    if world:
        os.makedirs(WORLD_DIR, exist_ok=True)
        visited = set()
        if os.path.exists(visited_file):
            with open(visited_file) as f:
                visited = {tuple(int(v) for v in l.split(",")) for l in f if "," in l}
        skip = {c.strip().upper() for c in args.skip_countries.split(",")} if args.skip_countries else set()
        towns = []
        for region in args.world.upper().split("+"):
            towns += (holiday_spots(args.min_hotels, args.countries, skip) if region == "HOLIDAY"
                      else world_towns(region, args.min_pop, args.countries, skip, args.cover))
        plan = WorldPlan(towns, visited, os.path.join(WORLD_DIR, "follow.txt"), skip)
        log(f"world scan {args.world.upper()} (towns of {args.min_pop}+ people"
            + (f", holiday spots with {args.min_hotels}+ hotels" if "HOLIDAY" in args.world.upper() else "")
            + f"{', ' + args.countries if args.countries else ''}"
            + (f", skipping {','.join(sorted(skip))}" if skip else "") + f"): {len(towns)} towns/spots, "
            f"{len(visited)} screens done before, {len(plan.follow)} queued to follow")
        places = None
    elif args.links_file:
        with open(args.links_file) as f:
            places = places_from_text(f.read())
    elif args.area:
        lat, lng = (float(v) for v in args.area.split(","))
        places = grid(lat, lng, args.radius_km)
    else:
        places = places_from_text(" ".join(args.links))
    if not world and not places:
        log("no places given (csx:// links, lat,lng pairs, or --area)")
        return

    def jobs():
        if world:
            last = None
            while (j := plan.next()):
                key, name, kind = j
                if kind == "probe" and name != last:
                    log(f"town {plan.ti}/{len(towns)}: {name}")
                    last = name
                yield cell_centre(*key), key, name, kind
        else:
            for p in places:
                yield p, None, "", ""

    run_dir = WORLD_DIR if world else os.path.join(HERE, "logs", "scan", time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(run_dir, exist_ok=True)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    log(f"looking for faded {', '.join(list(templates) + ['fuji'])}, following faded "
        f"{', '.join(sorted({h[1] for h in hints.values()} - {'fuji'}))}; results in {run_dir}"
        + ("" if world else f" ({len(places)} places)"))
    hits = []
    hits_csv = os.path.join(run_dir, "hits.csv")
    if world and os.path.exists(hits_csv):
        with open(hits_csv, newline="") as f:
            hits = [{"n": r["n"], "link": r["link"], "summary": f"{r.get('place', '')} faded {r['faded']}",
                     "image": r["image"]} for r in csv.DictReader(f)]
    new_csv = not (world and os.path.exists(hits_csv))
    n = 0
    with open(hits_csv, "a" if world else "w", newline="") as fcsv, \
            open(visited_file if world else os.devnull, "a") as fvisited:
      async with Shots() as shots:
        out = csv.writer(fcsv)
        if new_csv:
            out.writerow(["n", "link", "faded", "active", "image", "place"])
        for (lat, lng), key, place, kind in jobs():
            if stop.is_set():
                break
            n += 1
            waited = False
            while (why := phone_ready()) and not stop.is_set():
                if not waited:
                    log(f"{why} - waiting (the scan never opens the game)")
                    waited = True
                await asyncio.sleep(10)
            if stop.is_set():
                break
            url = link(lat, lng)
            t0 = time.time()
            ssh(f'{device.UIOPEN} --url "{url}"')
            img = await settled(shots, t0)
            told = False
            while light_map(img) and not stop.is_set():
                if not told:
                    log("the map is in the light style - set Cheapshot's map back to dark "
                        "(the scan only works on it); waiting")
                    told = True
                try:
                    await asyncio.wait_for(stop.wait(), 10)
                except asyncio.TimeoutError:
                    pass
                img = await settled(shots, time.time())
            if stop.is_set():
                break
            found = find_buildings(img, templates)
            cheap = find_hints(img, hints)
            fuji = [b for b in cheap if b[0] == "fuji"]
            if sum(1 for b in fuji if b[4]) >= FUJI_MIN:
                found += fuji
            faded = [b for b in found if b[4]]
            cheap_faded = sum(1 for b in cheap if b[4])
            abandoned = cheap_faded >= ABANDONED or bool(faded)
            kinds = list(templates) + ["fuji"]
            count = lambda bs: ", ".join(f"{sum(1 for b in bs if b[0] == k)} {k}"
                                         for k in kinds if any(b[0] == k for b in bs))
            head = f"{n} {kind} {place}" if world else f"{n}/{len(places)}"
            line = (f"{head} {url}  faded: {count(faded) or '-'}  active: {count([b for b in found if not b[4]]) or '-'}"
                    f"  faded cheap: {cheap_faded}" + ("  -> abandoned, following" if world and abandoned else ""))
            if len(faded) >= args.min_faded:
                for kind_, x, y, v, fd in cheap:
                    if fd:
                        cv2.circle(img, (x, y), 6, (0, 165, 255), 2)
                for name, x, y, v, fd in found:
                    cv2.circle(img, (x, y), 24, (0, 0, 255) if fd else (0, 200, 0), 3)
                image = f"{key[0]}_{key[1]}.jpg" if world else f"{n:04d}.jpg"
                cv2.imwrite(os.path.join(run_dir, image), img, [cv2.IMWRITE_JPEG_QUALITY, 80])
                summary = (f"{place} faded {count(faded)} (levels ~{', '.join(LEVELS.get(k, '?') for k in kinds if any(b[0] == k for b in faded))})"
                           f"; {cheap_faded} faded cheap buildings around")
                hits.append({"n": len(hits) + 1 if world else n, "link": url, "summary": summary, "image": image})
                out.writerow([len(hits) if world else n, url, count(faded), count([b for b in found if not b[4]]), image, place])
                fcsv.flush()
                report(run_dir, hits)
                log("HIT " + line)
            else:
                log(line)
            if world:
                fvisited.write("%d,%d\n" % key)
                fvisited.flush()
                plan.done(key, place, abandoned)
            if args.pause_every and n % args.pause_every == 0:
                log(f"pause {args.pause_sec} s")
                try:
                    await asyncio.wait_for(stop.wait(), args.pause_sec)
                except asyncio.TimeoutError:
                    pass
            else:
                try:
                    await asyncio.wait_for(stop.wait(), args.delay)
                except asyncio.TimeoutError:
                    pass
    report(run_dir, hits)
    log(("stopped" if stop.is_set() else "done") + f": {len(hits)} places with faded high-level buildings - "
        f"{os.path.join(run_dir, 'report.html')}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("links", nargs="*", help="csx:// links or lat,lng pairs")
    ap.add_argument("--links-file", help="a text file holding csx:// links or lat,lng pairs")
    ap.add_argument("--area", help="LAT,LNG: scan a grid of screens around this point")
    ap.add_argument("--radius-km", type=float, default=3.0, help="grid radius for --area")
    ap.add_argument("--world", help="scan every town of a continent: " + ", ".join(CONTINENTS) + " or ALL; "
                    "HOLIDAY for hotel spots; join with + (EU+HOLIDAY: Europe, then the hotels)")
    ap.add_argument("--min-hotels", type=int, default=MIN_HOTELS, help="holiday scan: hotels on a screen to scan it")
    ap.add_argument("--fetch-hotels", action="store_true", help="download the hotel lists for the holiday scan and exit")
    ap.add_argument("--min-pop", type=int, default=5000, help="world scan: smallest town (people)")
    ap.add_argument("--countries", help="world scan: only these countries, e.g. NL,BE,DE")
    ap.add_argument("--skip-countries", help="world scan: leave these countries out, e.g. RU")
    ap.add_argument("--cover", choices=list(COVER), default="probe",
                    help=f"world scan, towns of {COVER_POP}+: probe (a few screens), quarter / half / full (a lattice over the city)")
    ap.add_argument("--min-faded", type=int, default=1, help="faded buildings needed to list a place")
    ap.add_argument("--delay", type=float, default=2.0, help="seconds between places")
    ap.add_argument("--pause-every", type=int, default=50, help="take a break after this many places")
    ap.add_argument("--pause-sec", type=float, default=60.0, help="length of that break")
    ap.add_argument("--controller", help="ignored (the panel passes it to every bot)")
    a = ap.parse_args()
    if a.fetch_hotels:
        fetch_hotels([c.strip().upper() for c in a.countries.split(",")] if a.countries else HOLIDAY_COUNTRIES)
    else:
        asyncio.run(main(a))
