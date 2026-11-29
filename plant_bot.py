#!/usr/bin/env python3
"""Independent iPhone 11 / iOS 15.5 Build All and Upgrade All gesture prototype."""

import argparse
import socket
import time

REF_SIZE = (828, 1792)
BUBBLE = (774, 905)
BUTTONS = {"build": (490, 1070), "upgrade": (586, 1070), "capture": (681, 1070)}  # 📍, Up!, 🤑
DOWN, MOVE, UP = 1, 2, 0


class ZXTouch:
    """Minimal local TCP client for the ZXTouch RootHide daemon on port 6000."""

    def __init__(self, host="127.0.0.1", port=6000):
        self.conn = socket.create_connection((host, port), timeout=5)
        self.conn.settimeout(5)
        self.buffer = bytearray()

    def close(self):
        self.conn.close()

    def _line(self):
        while b"\r\n" not in self.buffer:
            chunk = self.conn.recv(1024)
            if not chunk:
                raise ConnectionError("ZXTouch closed the connection")
            self.buffer.extend(chunk)
        end = self.buffer.index(b"\r\n") + 2
        line = bytes(self.buffer[:end]).strip()
        del self.buffer[:end]
        return line.decode("utf-8", "replace")

    def screen_size(self):
        self.conn.sendall(b"251\r\n")
        reply = self._line().split(";;")
        if len(reply) < 3 or reply[0] != "0":
            raise RuntimeError("Cannot read ZXTouch screen size: " + ";;".join(reply))
        return round(float(reply[1])), round(float(reply[2]))

    def touch(self, kind, x, y, finger=1):
        # ZXTouch's documented protocol uses coordinates multiplied by 10.
        payload = "1{}{:02d}{:05d}{:05d}".format(kind, finger, int(x * 10), int(y * 10))
        self.conn.sendall(("10" + payload + "\r\n").encode("ascii"))


def scaled_points(size, action):
    width, height = size
    if width <= 0 or height <= 0:
        raise ValueError("Invalid device screen dimensions")
    if abs(width / height - REF_SIZE[0] / REF_SIZE[1]) > 0.03:
        raise ValueError("Unexpected screen aspect ratio. Confirm portrait orientation.")
    def scale(point):
        x = round(point[0] * width / REF_SIZE[0])
        y = round(point[1] * height / REF_SIZE[1])
        if not (0 <= x < width and 0 <= y < height):
            raise ValueError("Gesture coordinates out of screen bounds")
        return (x, y)
    return scale(BUBBLE), scale(BUTTONS[action])


def drag(device, start, end, hold=0.12, duration=0.30, steps=10):  # ~1 s on the bubble opens the chat
    """Press bubble, slide to selected command, release even after an error."""
    pressed = False
    last = start
    try:
        device.touch(DOWN, *start)
        pressed = True
        time.sleep(hold)
        for index in range(1, steps + 1):
            u = index / steps
            ease = u * u * (3 - 2 * u)
            last = (
                round(start[0] + (end[0] - start[0]) * ease),
                round(start[1] + (end[1] - start[1]) * ease),
            )
            device.touch(MOVE, *last)
            time.sleep(duration / steps)
    finally:
        if pressed:
            device.touch(UP, *last)


def tap(device, point, hold=0.06):
    """A short tap (lifted even after an error)."""
    try:
        device.touch(DOWN, *point)
        time.sleep(hold)
    finally:
        device.touch(UP, *point)


def pinch(device, center, start_gap, end_gap, duration=0.45, steps=12):
    """Two-finger pinch around center: fingers on a vertical line, gap start_gap -> end_gap px.

    end_gap > start_gap zooms in, smaller zooms out. Both fingers are always lifted.
    """
    cx, cy = center
    down = []
    try:
        for finger, sign in ((1, -1), (2, 1)):
            device.touch(DOWN, cx, round(cy + sign * start_gap / 2), finger)
            down.append(finger)
        time.sleep(0.05)
        for i in range(1, steps + 1):
            u = i / steps
            gap = start_gap + (end_gap - start_gap) * u * u * (3 - 2 * u)
            for finger, sign in ((1, -1), (2, 1)):
                device.touch(MOVE, cx, round(cy + sign * gap / 2), finger)
            time.sleep(duration / steps)
    finally:
        for finger, sign in ((1, -1), (2, 1)):
            if finger in down:
                device.touch(UP, cx, round(cy + sign * end_gap / 2), finger)


def parse_args():
    parser = argparse.ArgumentParser(description="ZXTouch Build All / Upgrade All swipe tester")
    parser.add_argument("--action", choices=("build", "upgrade", "build-then-upgrade"),
                        default="upgrade", help="One build, one upgrade, or build followed by upgrades")
    parser.add_argument("--count", type=int, default=1,
                        help="Number of upgrades; 0 means repeat indefinitely")
    parser.add_argument("--interval", type=float, default=1.5,
                        help="Seconds between successive upgrades")
    parser.add_argument("--build-delay", type=float, default=1.0,
                        help="Seconds to wait after Build All before starting upgrades")
    parser.add_argument("--hold", type=float, default=0.12,
                        help="Seconds to hold chat bubble before dragging")
    parser.add_argument("--duration", type=float, default=0.30,
                        help="Seconds used for the drag")
    parser.add_argument("--steps", type=int, default=10,
                        help="Number of intermediate touch movements")
    parser.add_argument("--host", default="127.0.0.1",
                        help="ZXTouch host (run locally on phone; keep on loopback)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print coordinates, do not connect or touch")
    args = parser.parse_args()
    if args.count < 0 or min(args.interval, args.build_delay, args.hold, args.duration) < 0:
        parser.error("Count and timing values must not be negative")
    if not 1 <= args.steps <= 100:
        parser.error("Steps must be between 1 and 100")
    if args.action == "build" and args.count == 0:
        parser.error("Build All is performed once; use --action build-then-upgrade for a loop")
    return args


def run(args):
    device = None
    size = REF_SIZE
    try:
        if not args.dry_run:
            device = ZXTouch(args.host)
            size = device.screen_size()
        print("Screen: {}x{}; reference: {}x{}".format(*size, *REF_SIZE), flush=True)
        build = scaled_points(size, "build")
        upgrade = scaled_points(size, "upgrade")

        def act(name, points):
            print("{}: bubble {} -> {}".format(name.upper(), *points), flush=True)
            if device:
                drag(device, *points, args.hold, args.duration, args.steps)

        if args.action in ("build", "build-then-upgrade"):
            act("build all", build)
            if args.action == "build":
                return
            if device:
                time.sleep(args.build_delay)

        if args.action in ("upgrade", "build-then-upgrade"):
            if args.dry_run:
                act("upgrade all (preview)", upgrade)
                return
            iteration = 0
            while args.count == 0 or iteration < args.count:
                act("upgrade all", upgrade)
                iteration += 1
                if args.count == 0 or iteration < args.count:
                    time.sleep(args.interval)
    except KeyboardInterrupt:
        print("Stopped by Ctrl+C", flush=True)
    finally:
        if device:
            device.close()


if __name__ == "__main__":
    run(parse_args())
