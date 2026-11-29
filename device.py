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
import subprocess
import sys

import cv2
import numpy as np
from pymobiledevice3.exceptions import AlreadyMountedError, InvalidServiceError
from pymobiledevice3.lockdown import create_using_usbmux
from pymobiledevice3.services.mobile_image_mounter import auto_mount
from pymobiledevice3.services.screenshot import ScreenshotService

import plant_bot

SSH_PORT, ZX_PORT = 2222, 16000  # local ports: SSH via usbmux, ZXTouch via an SSH tunnel
GEOSHIM = "/var/jb/usr/local/bin/geoshim"
CHAT_CLOSE_TAP = (414, 600)  # middle of the upper half: plain map above the chat field
PROFILE_BAR = (620, 1715)  # plain white part of the bottom profile bar (828x1792 screen)
KILLALL = "/var/jb/usr/bin/killall"
GAME_PROCESS = "Cheapshot"  # only checked; the bot never opens or closes the game
SSH = ["ssh", "-p", str(SSH_PORT), "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
       "-o", "ControlMaster=auto", "-o", "ControlPath=~/.ssh/cm-plantbot-%p", "-o", "ControlPersist=120",
       "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2",  # drop a dead Wi-Fi link fast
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
        if not _port_open(SSH_PORT):
            self.forwarders.append(subprocess.Popen(
                [sys.executable, "-m", "pymobiledevice3", "usbmux", "forward", str(SSH_PORT), "22"],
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
        lockdown = await create_using_usbmux()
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
            lockdown = await create_using_usbmux()
            self.shots = ScreenshotService(lockdown)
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

    async def _run(self, command):
        """Run a shell command on the phone over SSH; returns its exit code."""
        proc = await asyncio.create_subprocess_exec(*SSH, command, stdout=asyncio.subprocess.DEVNULL,
                                                    stderr=asyncio.subprocess.DEVNULL)
        return await asyncio.wait_for(proc.wait(), timeout=15)

    async def game_running(self):
        return await self._run(f"{KILLALL} -0 {GAME_PROCESS}") == 0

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
        plant_bot.pinch(self.zx, (200, 1250), start, round(start * factor))

    def recenter(self):
        """Tap the white profile bar at the bottom (name, level): the game centres the camera on
        the player again. The tap lands right of the level-up text, on plain white."""
        plant_bot.tap(self.zx, PROFILE_BAR)

    def close_chat(self):
        """Tap the map in the upper half, which closes the chat field and its keyboard. Only
        called while screen.chat_open() sees it."""
        plant_bot.tap(self.zx, CHAT_CLOSE_TAP)

    def gesture(self, action):
        """Hold the chat bubble, slide to 📍 Build all or Up! (Upgrade all), let go."""
        start, end = plant_bot.scaled_points((828, 1792), action)
        plant_bot.drag(self.zx, start, end)
