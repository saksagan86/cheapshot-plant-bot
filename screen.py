"""Reading the game screen on an iPhone 11 (828x1792 screenshots, portrait, north up).

Measured on 2026-11-28: the build ring around the player is ~150 m in radius (309 px at the
normal zoom, 2.05 px per metre). The game zooms the map out while walking, so every screenshot
is measured again: the player's face is found, then the ring around it, and the ring's radius
gives the scale. Emoji keep their on-screen size at any zoom.
"""
import os
from dataclasses import dataclass

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
SIZE = (828, 1792)
RING_M = 309 / 2.05            # ~150.7 m
MAP_TOP, MAP_BOTTOM = 135, 1640  # below the HUD, above the bottom profile sheet
# right-edge buttons (🔍, gift, trophy, chat bubble): ignored when reading the map
RIGHT_PANEL = (725, 520, 828, 960)
DEFAULT_PLAYER, DEFAULT_RING_PX = (413, 905), 309
GRID_M = 114 / 2.05            # plants stand on a grid ~55.6 m apart (114 px at normal zoom)
CAPACITY = 17                  # places for buildings inside the small circle

_MAGNIFIER = cv2.imread(os.path.join(HERE, "images", "magnifier.png"))


@dataclass
class View:
    """Where the player and its build ring are on one screenshot."""
    player: tuple
    ring_px: int
    measured: bool

    @property
    def px_per_m(self):
        return self.ring_px / RING_M

    def to_metres(self, x, y):
        """Screen point -> (east, north) metres from the player."""
        return (x - self.player[0]) / self.px_per_m, (self.player[1] - y) / self.px_per_m

    def visible_box_m(self):
        """The map on screen as (east0, north0, east1, north1) metres from the player."""
        e0, n1 = self.to_metres(0, MAP_TOP)
        e1, n0 = self.to_metres(SIZE[0], MAP_BOTTOM)
        return e0, n0, e1, n1

    def in_ring(self, points, margin_px=30):
        r2 = (self.ring_px + margin_px) ** 2
        return [p for p in points if (p[0] - self.player[0]) ** 2 + (p[1] - self.player[1]) ** 2 <= r2]


def _in_panel(x, y):
    x0, y0, x1, y1 = RIGHT_PANEL
    return x0 <= x <= x1 and y0 <= y <= y1


PROFILE_WHITE = (1690, 1745, 560, 800)   # y0, y1, x0, x1: plain white part of the bottom profile bar


def dimmed(img):
    """An iOS alert ("20% battery remaining"), Control Center or a game popup darkens the whole
    screen. The 🔍 button still shows through it, but the profile bar at the bottom, pure white
    (255) on the plain map, turns gray."""
    y0, y1, x0, x1 = PROFILE_WHITE
    return img[y0:y1, x0:x1].min() < 235


def _blue(img, y0, y1, x0, x1):
    """Share of iOS-blue pixels (the game's pill labels, the keyboard's send key) in a box."""
    hsv = cv2.cvtColor(img[y0:y1, x0:x1], cv2.COLOR_BGR2HSV)
    return float(cv2.inRange(hsv, (100, 150, 200), (118, 255, 255)).mean()) / 255


def chat_open(img):
    """The chat text field ("Say something") with the keyboard: a long press on the chat bubble
    opens it (a touch delayed over Wi-Fi). Seen: the blue send key bottom right of the keyboard,
    the blue text pill above the keyboard, the dark keyboard between them."""
    if not dimmed(img):
        return False
    send_key = _blue(img, 1550, 1620, 650, 800) > 0.6
    pill = _blue(img, 900, 1150, 300, 530) > 0.12
    keyboard = float(img[1120:1180, 0:828].mean()) < 40
    return send_key and pill and keyboard


def on_map(img):
    """The plain map: the 🔍 button on the right edge shows (no menu, shop or popup) and nothing
    darkens the screen (system alerts)."""
    if dimmed(img):
        return False
    if _MAGNIFIER is None:
        return True
    r = cv2.matchTemplate(img[480:660, 700:828], _MAGNIFIER, cv2.TM_CCOEFF_NORMED)
    _, score, _, (x, y) = cv2.minMaxLoc(r)
    # Zoomed far out, emoji show through the translucent button panel and the score drops to
    # ~0.7 (other screens: ~0.35), but the button is always at the same spot.
    return score > 0.55 and abs(x - 40) <= 8 and abs(y - 60) <= 8


def find_player(img):
    """Centre of the player's face: the big beige round blob nearest the middle of the screen.
    The camera does not always keep the player in the middle (seen at x=173), so the whole map
    width counts, except the right-hand button panel."""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    m = cv2.inRange(hsv, (12, 20, 150), (35, 110, 255))
    m[:MAP_TOP] = 0
    m[MAP_BOTTOM:] = 0
    n, _, st, cen = cv2.connectedComponentsWithStats(m)
    best = None
    for s, c in zip(st[1:], cen[1:]):
        _, _, w, h, a = s
        if (a > 2500 and 0.75 < w / h < 1.33 and a > 0.5 * w * h
                and 40 < c[0] < SIZE[0] - 40 and not _in_panel(c[0], c[1])):
            d = (c[0] - SIZE[0] / 2) ** 2 + (c[1] - SIZE[1] / 2) ** 2
            if best is None or d < best[0]:
                best = (d, (int(c[0]), int(c[1])))
    return best and best[1]


def find_ring(img, player):
    """Radius in px of the thin light circle around the player, or None."""
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    th = cv2.morphologyEx(g, cv2.MORPH_TOPHAT, np.ones((7, 7), np.uint8))
    ys, xs = np.nonzero(th > 40)
    d = np.hypot(xs - player[0], ys - player[1])
    hist, edges = np.histogram(d, bins=np.arange(50, 700, 2))  # ~90 px when zoomed far out
    score = hist / (2 * np.pi * (edges[:-1] + 1))
    i = int(np.argmax(score))
    if score[i] < 0.35 or score[i] < 2.5 * np.median(score):  # crowded maps raise the median
        return None
    return int(edges[i] + 1)


def view(img):
    p = find_player(img)
    r = find_ring(img, p) if p else None
    if p and r:
        return View(p, r, True)
    if p:  # zoomed fully out the circle isn't drawn: take the scale from the plant grid
        g = grid_px(img)
        if g:
            return View(p, int(round(g / GRID_M * RING_M)), True)
    return View(p or DEFAULT_PLAYER, DEFAULT_RING_PX, False)


def _colourful(img):
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    m = ((s > 100) & (v > 45) & ~((h >= 8) & (h <= 22)) & ~((h >= 90) & (h <= 130))).astype(np.float32)
    m[:MAP_TOP] = 0
    m[MAP_BOTTOM:] = 0
    x0, y0, x1, y1 = RIGHT_PANEL
    m[y0:y1, x0:x1] = 0
    return m


def grid_px(img):
    """Horizontal spacing of the plant grid in px (autocorrelation of the plant colours), or None."""
    m = _colourful(img)
    if m.mean() < 0.02:
        return None
    f = np.fft.rfft2(m - m.mean())
    ac = np.fft.fftshift(np.fft.irfft2(f * np.conj(f), s=m.shape))
    cy, cx = np.array(ac.shape) // 2
    row = ac[cy - 3:cy + 4, cx + 15:cx + 150].max(axis=0)
    i = int(np.argmax(row))
    if row[i] < 0.25 * ac[cy, cx]:
        return None
    return 15 + i


def water(img):
    """Half-resolution mask of water (the map's blue), 1 = water."""
    small = cv2.resize(img, (SIZE[0] // 2, SIZE[1] // 2), interpolation=cv2.INTER_AREA)
    hsv_s = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    w = ((hsv_s[..., 0] >= 95) & (hsv_s[..., 0] <= 125) & (hsv_s[..., 1] > 60)).astype(np.uint8)
    return cv2.morphologyEx(w, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))


def coverage(img, v):
    """(buildings, plants) maps: for every point (half resolution), the share of a circle-sized
    disk around it that is covered by anything / by colourful low-level plants. Works at any
    zoom; fully zoomed out (mods and badges hidden) it is cleanest."""
    small = cv2.resize(img, (SIZE[0] // 2, SIZE[1] // 2), interpolation=cv2.INTER_AREA)
    bg = cv2.medianBlur(small, 31)
    occ = (cv2.absdiff(small, bg).astype(np.int16).sum(2) > 70).astype(np.uint8)
    occ |= water(img)   # can't build on water
    occ = cv2.dilate(occ, np.ones((3, 3), np.uint8)).astype(np.float32)
    col = cv2.resize(_colourful(img), (SIZE[0] // 2, SIZE[1] // 2), interpolation=cv2.INTER_AREA)
    col = cv2.dilate((col > 0.3).astype(np.uint8), np.ones((3, 3), np.uint8)).astype(np.float32)
    # Hidden parts: the HUD, the button panel, the player's own face (~90 px wide at every zoom,
    # so far out it covers a third of the small circle) and the blue "Upgrade all" label above
    # it. They are left out and the share is taken over what is visible (what is under the face
    # is assumed to look like the rest of the circle).
    seen = np.ones_like(occ)
    seen[:MAP_TOP // 2] = 0
    seen[MAP_BOTTOM // 2:] = 0
    x0, y0, x1, y1 = RIGHT_PANEL
    seen[y0 // 2:y1 // 2, x0 // 2:x1 // 2] = 0
    px, py = v.player[0] // 2, v.player[1] // 2
    cv2.circle(seen, (px, py), max(8, v.ring_px // 8, 25), 0, -1)
    seen[max(0, py - 62):max(0, py - 28), max(0, px - 52):px + 52] = 0
    occ *= seen
    col *= seen
    r = max(4, v.ring_px // 2)
    yy, xx = np.mgrid[-r:r + 1, -r:r + 1]
    disk = ((xx ** 2 + yy ** 2) <= r * r).astype(np.float32)
    disk /= disk.sum()
    share = np.maximum(cv2.filter2D(seen, -1, disk, borderType=cv2.BORDER_CONSTANT), 0.3)
    return (cv2.filter2D(occ, -1, disk, borderType=cv2.BORDER_CONSTANT) / share,
            cv2.filter2D(col, -1, disk, borderType=cv2.BORDER_CONSTANT) / share)


def glow(img, v):
    """Orange glow (px) around the player. It marks boosted buildings, NOT upgrades: not used
    to decide anything, kept only for inspection."""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    h, s, val = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    g = ((h >= 10) & (h <= 24) & (s >= 120) & (val >= 90) & (val <= 235)).astype(np.uint8)
    g[:MAP_TOP] = 0
    g[MAP_BOTTOM:] = 0
    x0, y0, x1, y1 = RIGHT_PANEL
    g[y0:y1, x0:x1] = 0
    g = cv2.morphologyEx(g, cv2.MORPH_OPEN, np.ones((7, 7), np.uint8))
    near = np.zeros_like(g)
    cv2.circle(near, v.player, int(v.ring_px * 2.5), 1, -1)
    return int((g & near).sum())


def objects(img, v):
    """Screen points of anything standing on the map (buildings of any player, plants, badges).

    The map itself is flat colour; buildings are emoji that differ strongly from the local
    background. Thin things (road edges, street names, the ring line) are opened away.
    Nearby hits (a building and its owner badge) are merged into one. Emoji shrink when the map
    zooms out, so sizes and the merge distance scale with the ring.
    """
    f = max(0.35, min(1.0, v.ring_px / DEFAULT_RING_PX))
    k = 5 if f > 0.7 else 3
    small = cv2.resize(img, (SIZE[0] // 2, SIZE[1] // 2), interpolation=cv2.INTER_AREA)
    bg = cv2.medianBlur(small, 31)
    d = cv2.absdiff(small, bg).astype(np.int16).sum(2)
    m = (d > 70).astype(np.uint8) * 255
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((k, k), np.uint8))
    m = cv2.dilate(m, np.ones((k, k), np.uint8))
    n, _, st, cen = cv2.connectedComponentsWithStats(m)
    pts = []
    for i in range(1, n):
        _, _, w, h, a = st[i]
        x, y = int(cen[i][0] * 2), int(cen[i][1] * 2)
        if a < 60 * f * f or a > 4000 or max(w, h) > 3.5 * min(w, h):
            continue
        if not (MAP_TOP < y < MAP_BOTTOM) or _in_panel(x, y):
            continue
        if (x - v.player[0]) ** 2 + (y - v.player[1]) ** 2 < (70 * f) ** 2:  # the player itself
            continue
        pts.append((x, y))
    merged, r2 = [], (45 * f) ** 2
    for p in pts:
        if all((p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 >= r2 for q in merged):
            merged.append(p)
    return merged


BAR_YELLOW = np.array([67, 199, 246])   # BGR: the bars' flat UI yellow, the same at every zoom


def bars(img):
    """Upgrade progress bars, found by their exact flat yellow (emoji yellows are shaded and
    different): a thin filled strip of that colour with pure black right after it (the part
    still to fill), or a long one. Works when bars overlap, fully zoomed out included."""
    near = np.abs(img.astype(np.int16) - BAR_YELLOW).max(axis=2) <= 6
    m = near.astype(np.uint8)
    m[:MAP_TOP] = 0
    m[MAP_BOTTOM:] = 0
    x0, y0, x1, y1 = RIGHT_PANEL
    m[y0:y1, x0:x1] = 0
    black = img.max(axis=2) < 10
    n, _, st, cen = cv2.connectedComponentsWithStats(m)
    out = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if a < 12 or h > 14 or w < 3 or a < 0.6 * w * h:
            continue
        if w >= 25 or black[y:y + h, x + w:x + w + 4].mean() > 0.3:
            out.append((int(cen[i][0]), int(cen[i][1])))
    return out
def plants(img, v):
    """Screen points of low-level plants (🌵🌻🌹🌺🍄🌳🌲🎄): the colourful buildings.

    🗿 and everything above it (mountains, castles) is gray, so colour alone tells them apart.
    Left out: orange/brown (upgrade glow, roads), blue (water), the HUD and side buttons.
    Pickups and animals on the map can add a few false hits; good enough to rank places.
    """
    f = max(0.35, min(1.0, v.ring_px / DEFAULT_RING_PX))
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    h, s, val = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    m = ((s > 100) & (val > 45) & ~((h >= 8) & (h <= 22)) & ~((h >= 90) & (h <= 130))).astype(np.uint8)
    m[:MAP_TOP] = 0
    m[MAP_BOTTOM:] = 0
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    m = cv2.dilate(m, np.ones((5, 5), np.uint8))
    n, _, st, cen = cv2.connectedComponentsWithStats(m)
    out = []
    lo, hi = 150, 3600  # emoji shrink much less than the ring when zoomed out (🌵 ~37 px)
    for i in range(1, n):
        _, _, w, hh, a = st[i]
        x, y = int(cen[i][0]), int(cen[i][1])
        if not (lo <= a <= hi) or max(w, hh) > 2.5 * min(w, hh) or _in_panel(x, y):
            continue
        if (x - v.player[0]) ** 2 + (y - v.player[1]) ** 2 < (60 * f) ** 2:
            continue
        out.append((x, y))
    return out


# Bottom sheet of a selected building (Attack | Steal): the yellow Steal button.
STEAL_BUTTON = (615, 1590)
STEAL_AREA = (1545, 1640, 440, 790)   # y0, y1, x0, x1


def steal_button(img):
    """True when the yellow Steal button is on screen (a building is selected)."""
    y0, y1, x0, x1 = STEAL_AREA
    hsv = cv2.cvtColor(img[y0:y1, x0:x1], cv2.COLOR_BGR2HSV)
    return (cv2.inRange(hsv, (16, 110, 130), (32, 255, 255)) > 0).mean() > 0.5


def selected_building(img):
    """Centre of the translucent green disc the game draws under the selected building (seen
    while its Attack | Steal sheet is open), or None. Gold coins flying out of it while stealing
    often hide it, so it is found only now and then."""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    m = cv2.inRange(hsv, (42, 40, 70), (64, 110, 150))
    m[:MAP_TOP] = 0
    m[STEAL_AREA[0] - 60:] = 0        # the sheet
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    _, _, st, cen = cv2.connectedComponentsWithStats(m)
    best = None
    for (x, y, w, h, a), c in zip(st[1:], cen[1:]):
        if a > 3000 and 0.7 < w / h < 1.4 and a > 0.45 * w * h and not _in_panel(c[0], c[1]):
            if best is None or a > best[0]:
                best = (a, (int(c[0]), int(c[1])))
    return best and best[1]
