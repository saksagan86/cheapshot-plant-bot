#!/usr/bin/env python3
"""Walk the player a short way on roads, GeoShim-style (small steps, never a jump).

    python3 goto.py --east -45            # ~45 m west
    python3 goto.py --north 100 --east 30
"""
import argparse
import asyncio

import geo
from device import Device
from farm import ROADS, log, walk


async def main(a):
    graph = geo.RoadGraph(ROADS)
    dev = await Device().open()
    try:
        pos = await dev.position()
        goal = geo.offset(pos, a.east, a.north)
        await walk(dev, graph, pos, goal, dry_run=False)
    finally:
        try:
            await dev.move(await dev.position(), 0, -1)
        except Exception:
            pass
        dev.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--east", type=float, default=0.0, help="metres east (negative = west)")
    ap.add_argument("--north", type=float, default=0.0, help="metres north (negative = south)")
    try:
        asyncio.run(main(ap.parse_args()))
    except KeyboardInterrupt:
        pass
