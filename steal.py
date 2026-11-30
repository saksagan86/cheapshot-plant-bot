#!/usr/bin/env python3
"""Hold Steal: keeps a finger on the Steal button of the selected building.

You pick the building (tap it on the map). While its Attack | Steal sheet is open the bot holds
Steal down; when the sheet goes away (you closed it, you died, the building is gone) it lifts
the finger and waits until you select a building again, then holds Steal on that one.
It never taps anything else and never moves the player.
"""
import argparse
import asyncio
import signal
import time

import screen
from device import Device

CHECK_SEC = 0.7      # how often the screen is checked while holding


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


async def main(args):
    dev = await Device().open()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    holding, since, waiting_logged = False, 0.0, False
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
                        holding, since, waiting_logged = True, time.time(), False
                        log("Steal button found: holding it")
                elif holding:
                    dev.release(); holding = False
                    log(f"Steal button gone after {time.time() - since:.0f} s (sheet closed / died?): finger lifted, "
                        "select a building to continue")
                elif not waiting_logged:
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
