#!/usr/bin/env python3
"""Hold Steal: keeps a finger on the Steal button of the selected building.

You pick the building (tap it on the map). While its Attack | Steal sheet is open the bot holds
Steal down. The finger is lifted and put down again every REPRESS_SEC: when you pinch the map or
tap another building the game drops the held touch although the sheet stays, and this picks it up.

While stealing it remembers where the selected building is (the green disc under it), relative
to the player. When the sheet goes away (you died, or closed it) it waits for the plain map and
taps that spot again, a few times at most, so stealing carries on after a death. Popups and menus
(the kill list after a death) are left alone: the bot waits until they are closed. To stop, use
the panel's Stop - closing the sheet with X makes the bot select the building again.
It never taps anything else and never moves the player.
"""
import argparse
import asyncio
import signal
import time

import screen
from device import Device

CHECK_SEC = 0.7       # how often the screen is checked
REPRESS_SEC = 2.0     # lift and press Steal again this often (see above)
RESELECT_EVERY = 4.0  # seconds between taps on the remembered building
RESELECT_TRIES = 5    # taps before giving up and waiting for you to select one
RING_OK = (120, 700)  # a plausible ring radius in px; other measurements (seen: 41) are ignored


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def remember(img):
    """The selected building as (dx, dy, ring_px or None) from the player, or None."""
    b = screen.selected_building(img)
    if not b or not screen.find_player(img):
        return None
    v = screen.view(img)
    return (b[0] - v.player[0], b[1] - v.player[1], _ring(v))


def _ring(v):
    return v.ring_px if v.measured and RING_OK[0] <= v.ring_px <= RING_OK[1] else None


def target(img, spot):
    """Where the remembered building is on this screenshot (scaled if the zoom changed), or None."""
    if not screen.find_player(img):
        return None
    v = screen.view(img)
    dx, dy, ring = spot
    now = _ring(v)
    k = now / ring if ring and now else 1.0
    x, y = int(v.player[0] + dx * k), int(v.player[1] + dy * k)
    if not (20 < x < screen.SIZE[0] - 20 and screen.MAP_TOP < y < screen.STEAL_AREA[0] - 60):
        return None
    return x, y


async def main(args):
    dev = await Device().open()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    holding, since, pressed, waiting_logged = False, 0.0, 0.0, False
    spot, tries, last_try, popup_logged = None, 0, 0.0, False
    log("hold Steal: select a building (tap it) and the bot keeps Steal pressed")
    try:
        while not stop.is_set():
            if not await dev.game_running():
                if holding:
                    dev.release(); holding = False
                if not waiting_logged:
                    log("Cheapshot is closed - waiting")
                    waiting_logged = True
            else:
                img = await dev.screenshot()
                if screen.steal_button(img):
                    if not holding:
                        dev.hold(screen.STEAL_BUTTON)
                        holding, since, pressed, waiting_logged = True, time.time(), time.time(), False
                        tries, popup_logged = 0, False
                        log("Steal button found: holding it")
                    elif time.time() - pressed >= REPRESS_SEC:
                        dev.release()
                        await asyncio.sleep(0.05)
                        dev.hold(screen.STEAL_BUTTON)
                        pressed = time.time()
                    s = remember(img)
                    if s:
                        if spot is None:
                            log(f"selected building is {s[0]:+d},{s[1]:+d} px from the player: "
                                "it gets tapped again if the sheet goes away")
                        spot = s
                else:
                    if holding:
                        dev.release(); holding = False
                        log(f"Steal button gone after {time.time() - since:.0f} s (died / sheet closed?): "
                            "finger lifted" + (", selecting the building again" if spot else
                                               " - select a building to continue"))
                        tries, last_try, popup_logged, waiting_logged = 0, 0.0, False, False
                    if spot and tries < RESELECT_TRIES:
                        if not screen.on_map(img):
                            if not popup_logged:
                                log("a popup or menu is open (kill list?) - waiting until it closes, touching nothing")
                                popup_logged = True
                        elif time.time() - last_try >= RESELECT_EVERY:
                            p = target(img, spot)
                            if p:
                                tries += 1
                                last_try = time.time()
                                log(f"tapping the building at {p} (try {tries}/{RESELECT_TRIES})")
                                dev.tap_building(p)
                                await asyncio.sleep(1.2)
                                continue
                    elif spot and not waiting_logged:
                        log("the building did not get selected - select one yourself and stealing goes on")
                        waiting_logged = True
                    elif not spot and not waiting_logged:
                        log("no building selected: waiting until you tap one")
                        waiting_logged = True
            try:
                await asyncio.wait_for(stop.wait(), CHECK_SEC)
            except asyncio.TimeoutError:
                pass
    finally:
        try:
            dev.release()
        finally:
            dev.close()
        log("stopped: finger lifted" if holding else "stopped")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--controller", help="ignored (the panel passes it to every bot)")
    asyncio.run(main(ap.parse_args()))
