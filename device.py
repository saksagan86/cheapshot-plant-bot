"""The phone, over USB or Wi-Fi: GeoShim through SSH, screenshots, and ZXTouch gestures.

Needs on the phone: OpenSSH (key login for mobile), GeoShim, ZXTouch. On the Mac: pymobiledevice3.
SSH is reached with `pymobiledevice3 usbmux forward` (USB or Wi-Fi, started here if not running).
ZXTouch only accepts connections from the phone itself, so it is reached through an SSH tunnel.
"""
import asyncio
import json
import os
import shlex
import socket
import select
import subprocess
import sys
import tempfile
import threading
import time

import cv2
import numpy as np
from pymobiledevice3 import usbmux
from pymobiledevice3.exceptions import AlreadyMountedError, InvalidServiceError, NoDeviceConnectedError
from pymobiledevice3.lockdown import create_using_usbmux
from pymobiledevice3.services.crash_reports import CrashReportsManager
from pymobiledevice3.services.mobile_image_mounter import auto_mount
from pymobiledevice3.services.screenshot import ScreenshotService

import plant_bot

SSH_PORT, ZX_PORT = 2222, 16000  # local ports: SSH via usbmux, ZXTouch via an SSH tunnel
GEOSHIM = "/var/jb/usr/local/bin/geoshim"
CHAT_CLOSE_TAP = (414, 600)  # middle of the upper half: plain map above the chat field
PROFILE_BAR = (620, 1715)  # plain white part of the bottom profile bar (828x1792 screen)
KILLALL, UIOPEN = "/var/jb/usr/bin/killall", "/var/jb/usr/bin/uiopen"
GAME_PROCESS, GAME_BUNDLE = "Cheapshot", "co.cheapshot.new"
# The bot never closes the game, and opens it only after iOS killed it (jetsam, e.g. its 2200 MB
# memory limit) while GeoShim still holds the location: see farm.reopen_after_ios_kill.
SSH = ["ssh", "-p", str(SSH_PORT), "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
       "-o", "ControlMaster=auto", "-o", "ControlPath=~/.ssh/cm-plantbot-%p", "-o", "ControlPersist=120",
       "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2",  # drop a dead Wi-Fi link fast
       "mobile@127.0.0.1"]


# Runs on the phone: does whole gestures there (press, slide, let go) with exact timing, so a
# slow Wi-Fi/hotspot link can't stretch a press into a long press (which opens the chat).
AGENT = r"""
import sys, json, types
m = types.ModuleType("plant_bot")
exec(json.loads(sys.stdin.readline()), m.__dict__)
zx = m.ZXTouch("127.0.0.1", 6000)
print(json.dumps({"ok": True}), flush=True)
import signal
signal.signal(signal.SIGHUP, lambda *_: sys.exit(0))   # SSH dropped: still run the finally below
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
held = None   # a finger kept down by "down" (hold Steal); lifted on "up" and when the Mac goes away
try:
    for line in sys.stdin:
        try:
            c = json.loads(line)
            a = [tuple(x) if isinstance(x, list) else x for x in c.get("args", [])]
            r = None
            if c["fn"] == "size":
                r = zx.screen_size()
            elif c["fn"] in ("drag", "tap", "pinch"):
                r = getattr(m, c["fn"])(zx, *a)
            elif c["fn"] == "down":
                if held is None:
                    zx.touch(m.DOWN, *a[0], finger=9)
                    held = a[0]
            elif c["fn"] == "up":
                if held is not None:
                    zx.touch(m.UP, *held, finger=9)
                    held = None
            else:
                raise ValueError("unknown " + c["fn"])
            print(json.dumps({"ok": True, "r": r}), flush=True)
        except Exception as e:
            print(json.dumps({"ok": False, "e": repr(e)}), flush=True)
finally:
    if held is not None:
        zx.touch(m.UP, *held, finger=9)
"""


class PhoneAgent:
    """A Python process on the phone (over one SSH session) that performs the gestures."""

    def __init__(self):
        cmd = "/usr/bin/python3 -u -c " + shlex.quote(AGENT)
        self.proc = subprocess.Popen(
            ["ssh", "-p", str(SSH_PORT), "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
             "-o", "ControlMaster=no", "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2",
             "mobile@127.0.0.1", cmd],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.lock = threading.Lock()
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "plant_bot.py")) as f:
            self._send(json.dumps(f.read()))
        self._reply(15)

    def _send(self, line):
        self.proc.stdin.write((line + "\n").encode())
        self.proc.stdin.flush()

    def _reply(self, timeout):
        ready, _, _ = select.select([self.proc.stdout], [], [], timeout)
        line = self.proc.stdout.readline() if ready else b""
        if not line:
            raise ConnectionError("phone gesture helper not answering")
        r = json.loads(line)
        if not r["ok"]:
            raise RuntimeError("gesture failed on the phone: " + r["e"])
        return r.get("r")

    def call(self, fn, *args):
        with self.lock:
            self._send(json.dumps({"fn": fn, "args": list(args)}))
            return self._reply(15)

    def close(self):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        self.proc.terminate()


FARM_PHONE = "iPhone12,1"   # the farm phone is an iPhone 11 (iOS 15.5, jailbroken)
_udid = None


async def farm_phone_udid():
    """The farm phone's UDID among the devices the Mac sees. Other iPhones paired with this Mac
    on the same Wi-Fi (seen: an iPhone 15 Pro) are never used: without this the first device in
    the list was taken, and when the iPhone 11 dropped off the bot turned to the other phone."""
    global _udid
    devices = await usbmux.list_devices()
    if _udid and any(d.serial == _udid for d in devices):
        return _udid
    for d in devices:
        try:
            lockdown = await create_using_usbmux(serial=d.serial, autopair=False)
            if lockdown.product_type == FARM_PHONE:
                _udid = d.serial
                return _udid
        except Exception:
            continue
    raise NoDeviceConnectedError(f"the farm phone ({FARM_PHONE}, iPhone 11) is not connected")


def _port_open(port):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
        return True
    except OSError:
        return False


class Device:
    def __init__(self):
        self.forwarders = []
        self.shots = None
        self.zx = None
        self.agent = None
        self.lockdown = None

    async def open(self):
        udid = await farm_phone_udid()
        if not _port_open(SSH_PORT):
            self.forwarders.append(subprocess.Popen(
                [sys.executable, "-m", "pymobiledevice3", "usbmux", "forward", "--serial", udid, str(SSH_PORT), "22"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
            for _ in range(20):
                if _port_open(SSH_PORT):
                    break
                await asyncio.sleep(0.5)
        if not _port_open(ZX_PORT):
            self.forwarders.append(subprocess.Popen(
                ["ssh", "-p", str(SSH_PORT), "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                 "-o", "ControlMaster=no", "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2",
                 "-o", "ExitOnForwardFailure=yes", "-N", "-L", f"{ZX_PORT}:127.0.0.1:6000", "mobile@127.0.0.1"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
            for _ in range(20):
                if _port_open(ZX_PORT):
                    break
                await asyncio.sleep(0.5)
        lockdown = await create_using_usbmux(serial=udid)
        try:
            self.shots = ScreenshotService(lockdown)
            await self.shots.__aenter__()
        except InvalidServiceError:
            # After a phone restart the Developer Disk Image (needed for screenshots) is gone:
            # mount it again and retry once.
            print("screenshots unavailable (phone restarted?), mounting the Developer Disk Image", flush=True)
            try:
                await auto_mount(lockdown)
            except AlreadyMountedError:
                pass
            lockdown = await create_using_usbmux(serial=udid)
            self.shots = ScreenshotService(lockdown)
            await self.shots.__aenter__()
        self.lockdown = lockdown
        self.zx = plant_bot.ZXTouch("127.0.0.1", ZX_PORT)
        size = self.zx.screen_size()
        try:
            self.agent = PhoneAgent()
        except Exception as e:  # fall back to sending each touch from the Mac
            print(f"gestures from the Mac (phone helper failed: {type(e).__name__}: {e})", flush=True)
            self.agent = None
        if size != (828, 1792):
            raise RuntimeError(f"screen is {size}, this bot is calibrated for an iPhone 11 (828x1792) in portrait")
        return self

    def close(self):
        if self.agent:
            self.agent.close()
        if self.zx:
            self.zx.close()
        for p in self.forwarders:
            p.terminate()

    # GeoShim -------------------------------------------------------------------------------
    async def _ssh(self, *args):
        cmd = " ".join(shlex.quote(str(a)) for a in (GEOSHIM, *args))
        proc = await asyncio.create_subprocess_exec(*SSH, cmd, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE)
        out, err = await asyncio.wait_for(proc.communicate(), timeout=15)
        if proc.returncode:
            raise RuntimeError(f"geoshim {args[0]} failed: {err.decode().strip()}")
        return out.decode()

    async def _run(self, command):
        """Run a shell command on the phone over SSH; returns its exit code."""
        proc = await asyncio.create_subprocess_exec(*SSH, command, stdout=asyncio.subprocess.DEVNULL,
                                                    stderr=asyncio.subprocess.DEVNULL)
        return await asyncio.wait_for(proc.wait(), timeout=15)

    async def game_running(self):
        return await self._run(f"{KILLALL} -0 {GAME_PROCESS}") == 0

    async def open_game(self):
        """Start Cheapshot (only called after iOS killed it, see farm.reopen_after_ios_kill)."""
        await self._run(f"{UIOPEN} --bundleid {GAME_BUNDLE}")

    async def geoshim_status(self):
        return json.loads(await self._ssh("status", "--json"))

    async def ios_killed_game(self, since):
        """The reason iOS gave for killing Cheapshot (e.g. "per-process-limit": its memory limit)
        in a jetsam report written after `since` (epoch seconds), or None. A game closed by the
        user (swiped away) leaves no such report."""
        async with CrashReportsManager(self.lockdown) as reports:
            names = await reports.ls("/", 1)
            for name in sorted(names, reverse=True):
                base = os.path.basename(name)
                if not base.startswith("JetsamEvent-"):
                    continue
                try:
                    written = time.mktime(time.strptime(base[len("JetsamEvent-"):-len(".ips")], "%Y-%m-%d-%H%M%S"))
                except ValueError:
                    continue
                if written < since:
                    continue
                with tempfile.TemporaryDirectory() as out:
                    await reports.pull(out, name, progress_bar=False)
                    with open(os.path.join(out, base)) as f:
                        report = json.loads(f.read().split("\n", 1)[1])
                for p in report.get("processes", []):
                    if p.get("name") == GAME_PROCESS and p.get("reason"):
                        return p["reason"]
        return None

    async def position(self):
        st = json.loads(await self._ssh("status", "--json"))
        if not (st.get("enabled") and st.get("has_coordinate")):
            raise RuntimeError("GeoShim is not active (start it with a coordinate first)")
        return st["latitude"], st["longitude"]

    async def move(self, pos, speed_mps, course):
        await self._ssh("move", "-x", f"{pos[0]:.7f}", "-y", f"{pos[1]:.7f}",
                        "--speed", f"{speed_mps:.2f}", "--course", f"{course:.7f}")

    # Screen and touch ----------------------------------------------------------------------
    async def screenshot(self):
        data = await self.shots.take_screenshot()
        return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)

    def pinch(self, factor):
        """Zoom the map by about `factor` (>1 in, <1 out) with two fingers left of the player,
        clear of the right-hand buttons, the chat bubble and the bottom sheet."""
        factor = max(0.5, min(2.0, factor))
        start = 220 if factor >= 1 else 500
        self._do("pinch", (200, 1250), start, round(start * factor))

    def recenter(self):
        """Tap the white profile bar at the bottom (name, level): the game centres the camera on
        the player again. The tap lands right of the level-up text, on plain white."""
        self._do("tap", PROFILE_BAR)

    def close_chat(self):
        """Tap the map in the upper half, which closes the chat field and its keyboard. Only
        called while screen.chat_open() sees it."""
        self._do("tap", CHAT_CLOSE_TAP)

    def tap_building(self, point):
        """Tap a building on the map to select it again (Hold Steal, after the sheet went away)."""
        self._do("tap", point)

    def hold(self, point):
        """Put a finger down at `point` and keep it there until release() (the bot's
        Steal hold). Needs the phone helper: it lifts the finger itself if the Mac goes away."""
        if not self.agent:
            raise RuntimeError("holding needs the phone gesture helper (it lifts the finger if the link drops)")
        self.agent.call("down", point)

    def release(self):
        if self.agent:
            self.agent.call("up")

    def gesture(self, action):
        """Hold the chat bubble, slide to 📍 Build all or Up! (Upgrade all), let go."""
        start, end = plant_bot.scaled_points((828, 1792), action)
        self._do("drag", start, end)

    def _do(self, fn, *args):
        """A gesture, done on the phone itself when the helper runs there, else from the Mac."""
        if self.agent:
            try:
                return self.agent.call(fn, *args)
            except (ConnectionError, OSError, ValueError) as e:
                print(f"phone gesture helper lost ({type(e).__name__}), sending touches from the Mac", flush=True)
                self.agent.close()
                self.agent = None
        return getattr(plant_bot, fn)(self.zx, *args)


if __name__ == "__main__":   # `python device.py udid`: the farm phone's UDID, for the shell scripts
    if sys.argv[1:] == ["udid"]:
        try:
            print(asyncio.run(farm_phone_udid()))
        except NoDeviceConnectedError as e:
            sys.exit(str(e))
