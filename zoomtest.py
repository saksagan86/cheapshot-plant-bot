#!/usr/bin/env python3
"""Try the auto-zoom once: measure the small circle, pinch until it is readable, report."""
import asyncio

import screen
from device import Device
from farm import ensure_zoom, log


async def main():
    dev = await Device().open()
    try:
        v = screen.view(await dev.screenshot())
        log(f"before: circle {v.ring_px if v.measured else '?'} px")
        v = screen.view(await ensure_zoom(dev))
        log(f"after: circle {v.ring_px if v.measured else '?'} px")
    finally:
        dev.close()

asyncio.run(main())
