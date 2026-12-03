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

World scan: towns and villages from GeoNames (data/cities1000.txt, every place with 1000+ people;
see README), biggest first; a town gets one screen, a city a grid of screens that grows with its
size. Screens are snapped to a world grid so neighbouring towns don't scan the same ground twice,
and every scanned screen is remembered (logs/scan/world/visited.txt): stopping and starting again
carries on where it stopped. Its hits pile up in logs/scan/world/ (report.html).
"""
import argparse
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

import cv2
import numpy as np
from pymobiledevice3.lockdown import create_using_usbmux
from pymobiledevice3.services.screenshot import ScreenshotService

import device
import screen

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATES = os.path.join(HERE, "images", "scan")
LEVELS = {"castle": "120", "jcastle": "130", "acropolis": "140", "tokyotower": "150"}   # what the user told us
WORLD_DIR = os.path.join(HERE, "logs", "scan", "world")
CITIES = os.path.join(HERE, "data", "cities1000.txt")
COUNTRIES = os.path.join(HERE, "data", "countryInfo.txt")
CONTINENTS = ("EU", "NA", "SA", "AS", "AF", "OC")
MATCH = 0.62          # template match score for "this is that building"
FADED = 0.85
MIN_CONTRAST = 0.4      # a building has edges: flat map (park, river) matched by shape alone has far
                        # less (seen 0.26 at a false headstone; real ones 0.41 and up, faded castles ~0.6)
NOT_A_BUILDING = 0.55   # darker than this = a similar shape on the dark map, not a building (seen: 0.19)          # brighter than this share of the vivid template = an active player's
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


def world_screens(region, min_pop, countries, visited):
    """Screen cells to scan, biggest places first, each once, minus the ones already scanned."""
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
            if wanted is not None and c[8] not in wanted:
                continue
            if wanted is None and region != "ALL" and continent.get(c[8]) != region:
                continue
            towns.append((pop, float(c[4]), float(c[5]), c[1], c[8]))
    towns.sort(reverse=True)
    out, seen = [], set(visited)
    for pop, lat, lng, name, cc in towns:
        radius = 0.0 if pop < 20000 else min(12.0, 0.8 * math.sqrt(pop / 10000))
        for plat, plng in ([(lat, lng)] if radius == 0 else grid(lat, lng, radius)):
            key = cell(plat, plng)
            if key not in seen:
                seen.add(key)
                out.append((key, f"{name} ({cc})"))
    return out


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


def faded_count(h):
    """How many faded buildings a hit has (from its summary: "... faded 13 castle, 2 jcastle ...")."""
    m = re.search(r"faded ([^(]*)", h["summary"])
    return sum(int(n) for n in re.findall(r"(\d+) \w+", m.group(1))) if m else 0


def report(run_dir, hits):
    rows = []
    for h in sorted(hits, key=faded_count, reverse=True):   # most to capture first
        rows.append(f"<tr><td>{h['n']}</td><td><a href=\"{html.escape(h['link'])}\">{html.escape(h['link'])}</a>"
                    f"<br>{html.escape(h['summary'])}</td><td><a href=\"{h['image']}\"><img src=\"{h['image']}\" width=\"240\"></a></td></tr>")
    with open(os.path.join(run_dir, "report.html"), "w") as f:
        f.write("<!doctype html><meta charset=utf-8><title>Treasure scan</title>"
                "<style>body{font:14px system-ui;background:#111;color:#eee}a{color:#8cf}td{padding:6px;vertical-align:top}</style>"
                f"<h2>{len(hits)} places with faded high-level buildings (most first)</h2><table>{''.join(rows)}</table>")


async def main(args):
    templates = load_templates()
    world, names = bool(args.world), {}
    visited_file = os.path.join(WORLD_DIR, "visited.txt")
    if world:
        os.makedirs(WORLD_DIR, exist_ok=True)
        visited = set()
        if os.path.exists(visited_file):
            with open(visited_file) as f:
                visited = {tuple(int(v) for v in l.split(",")) for l in f if "," in l}
        todo = world_screens(args.world.upper(), args.min_pop, args.countries, visited)
        places = [cell_centre(*key) for key, _ in todo]
        names = {i: (key, name) for i, (key, name) in enumerate(todo, 1)}
        log(f"world scan {args.world.upper()} (towns of {args.min_pop}+ people"
            f"{', ' + args.countries if args.countries else ''}): {len(visited)} screens done before, {len(places)} to go")
    elif args.links_file:
        with open(args.links_file) as f:
            places = places_from_text(f.read())
    elif args.area:
        lat, lng = (float(v) for v in args.area.split(","))
        places = grid(lat, lng, args.radius_km)
    else:
        places = places_from_text(" ".join(args.links))
    if not places:
        log("nothing (left) to scan" if world else "no places given (csx:// links, lat,lng pairs, or --area)")
        return
    run_dir = WORLD_DIR if world else os.path.join(HERE, "logs", "scan", time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(run_dir, exist_ok=True)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    log(f"scanning {len(places)} places ({', '.join(templates)}); results in {run_dir}")
    hits = []
    hits_csv = os.path.join(run_dir, "hits.csv")
    if world and os.path.exists(hits_csv):
        with open(hits_csv, newline="") as f:
            hits = [{"n": r["n"], "link": r["link"], "summary": f"{r.get('place', '')} faded {r['faded']}",
                     "image": r["image"]} for r in csv.DictReader(f)]
    new_csv = not (world and os.path.exists(hits_csv))
    with open(hits_csv, "a" if world else "w", newline="") as fcsv, \
            open(visited_file if world else os.devnull, "a") as fvisited:
      async with Shots() as shots:
        out = csv.writer(fcsv)
        if new_csv:
            out.writerow(["n", "link", "faded", "active", "image", "place"])
        for n, (lat, lng) in enumerate(places, 1):
            if stop.is_set():
                break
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
            faded = [b for b in found if b[4]]
            count = lambda bs: ", ".join(f"{sum(1 for b in bs if b[0] == k)} {k}"
                                         for k in templates if any(b[0] == k for b in bs))
            place = names[n][1] if world else ""
            line = f"{n}/{len(places)} {place + ' ' if place else ''}{url}  faded: {count(faded) or '-'}  active: {count([b for b in found if not b[4]]) or '-'}"
            if len(faded) >= args.min_faded:
                for name, x, y, v, fd in found:
                    cv2.circle(img, (x, y), 24, (0, 0, 255) if fd else (0, 200, 0), 3)
                image = (f"{names[n][0][0]}_{names[n][0][1]}.jpg" if world else f"{n:04d}.jpg")
                cv2.imwrite(os.path.join(run_dir, image), img, [cv2.IMWRITE_JPEG_QUALITY, 80])
                summary = f"{place} faded {count(faded)} (levels ~{', '.join(LEVELS.get(k, '?') for k in templates if any(b[0] == k for b in faded))})"
                hits.append({"n": n, "link": url, "summary": summary, "image": image})
                out.writerow([len(hits) if world else n, url, count(faded), count([b for b in found if not b[4]]), image, place])
                fcsv.flush()
                report(run_dir, hits)
                log("HIT " + line)
            else:
                log(line)
            if world:
                fvisited.write("%d,%d\n" % names[n][0])
                fvisited.flush()
            if args.pause_every and n % args.pause_every == 0 and n < len(places):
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
    log(f"done: {len(hits)} places with faded high-level buildings - {os.path.join(run_dir, 'report.html')}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("links", nargs="*", help="csx:// links or lat,lng pairs")
    ap.add_argument("--links-file", help="a text file holding csx:// links or lat,lng pairs")
    ap.add_argument("--area", help="LAT,LNG: scan a grid of screens around this point")
    ap.add_argument("--radius-km", type=float, default=3.0, help="grid radius for --area")
    ap.add_argument("--world", help="scan every town of a continent: " + ", ".join(CONTINENTS) + " or ALL")
    ap.add_argument("--min-pop", type=int, default=5000, help="world scan: smallest town (people)")
    ap.add_argument("--countries", help="world scan: only these countries, e.g. NL,BE,DE")
    ap.add_argument("--min-faded", type=int, default=1, help="faded buildings needed to list a place")
    ap.add_argument("--delay", type=float, default=2.0, help="seconds between places")
    ap.add_argument("--pause-every", type=int, default=50, help="take a break after this many places")
    ap.add_argument("--pause-sec", type=float, default=60.0, help="length of that break")
    ap.add_argument("--controller", help="ignored (the panel passes it to every bot)")
    asyncio.run(main(ap.parse_args()))
