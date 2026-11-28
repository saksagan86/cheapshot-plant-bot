#!/bin/bash
# Double-click to start the farm bot. Close the window (or Ctrl+C) to stop; the player stays where it is.
# Keeps the Mac awake while it runs. Log: logs/farm-<date>.log
cd "$(dirname "$0")"
PY=python3
[ -x ../bot/.venv/bin/python ] && PY=../bot/.venv/bin/python
[ -x .venv/bin/python ] && PY=.venv/bin/python
caffeinate -i "$PY" -u farm.py 2>&1 | grep --line-buffered -v '^objc'
