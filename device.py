"""The phone, over USB: GeoShim through SSH, screenshots, and ZXTouch gestures.

Needs on the phone: OpenSSH (key login for mobile), GeoShim, ZXTouch. On the Mac: pymobiledevice3.
USB ports are forwarded with `pymobiledevice3 usbmux forward` (started here if not running).
"""
import asyncio
import json
import os
import shlex
import socket
import subprocess
import sys

import cv2
import numpy as np
from pymobiledevice3.lockdown import create_using_usbmux
from pymobiledevice3.services.screenshot import ScreenshotService

import plant_bot

SSH_PORT, ZX_PORT = 2222, 6000
GEOSHIM = "/var/jb/usr/local/bin/geoshim"
SSH = ["ssh", "-p", str(SSH_PORT), "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
       "-o", "ControlMaster=auto", "-o", "ControlPath=~/.ssh/cm-plantbot-%p", "-o", "ControlPersist=120",
       "mobile@127.0.0.1"]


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

    async def open(self):
        for local, remote in ((SSH_PORT, 22), (ZX_PORT, 6000)):
            if not _port_open(local):
                self.forwarders.append(subprocess.Popen(
                    [sys.executable, "-m", "pymobiledevice3", "usbmux", "forward", str(local), str(remote)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        for _ in range(20):
            if _port_open(SSH_PORT) and _port_open(ZX_PORT):
                break
            await asyncio.sleep(0.5)
        self.shots = ScreenshotService(await create_using_usbmux())
        await self.shots.__aenter__()
        self.zx = plant_bot.ZXTouch("127.0.0.1", ZX_PORT)
        size = self.zx.screen_size()
        if size != (828, 1792):
            raise RuntimeError(f"screen is {size}, this bot is calibrated for an iPhone 11 (828x1792) in portrait")
        return self

    def close(self):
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

    def gesture(self, action):
        """Hold the chat bubble, slide to 📍 Build all or Up! (Upgrade all), let go."""
        start, end = plant_bot.scaled_points((828, 1792), action)
        plant_bot.drag(self.zx, start, end)
