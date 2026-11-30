#!/bin/bash
# Double-click to start the Cheapshot control panel (map, WASD, pins, autopilot and the bots).
# It reaches the phone over USB or Wi-Fi through a usbmux forward of SSH on local port 2222.
cd "$(dirname "$0")"
# After a Mac restart the SSH agent is empty: load the key's passphrase saved in the Keychain
# (no prompt), else GeoShim/SSH logins fail with "Permission denied (publickey)".
ssh-add -l >/dev/null 2>&1 || ssh-add --apple-load-keychain >/dev/null 2>&1
PY=python3
[ -x ../.venv/bin/python ] && PY=../.venv/bin/python
[ -x ../../bot/.venv/bin/python ] && PY=../../bot/.venv/bin/python
if ! nc -z 127.0.0.1 2222 2>/dev/null; then
  # only to the farm phone (iPhone 11), never another iPhone paired with this Mac
  UDID=$(cd .. && "$PY" device.py udid) || { echo "$UDID"; read -r -p "Connect the iPhone 11, then press Enter "; UDID=$(cd .. && "$PY" device.py udid); }
  "$PY" -m pymobiledevice3 usbmux forward --serial "$UDID" 2222 22 >/dev/null 2>&1 &
  FWD=$!
  trap 'kill $FWD 2>/dev/null' EXIT
  sleep 2
fi
( sleep 1; open http://127.0.0.1:8766/ ) &
GEOSHIM_PORT=8766 GEOSHIM_SSH_TARGET=mobile@127.0.0.1 GEOSHIM_SSH_PORT=2222 \
GEOSHIM_BIN=/var/jb/usr/local/bin/geoshim GEOSHIM_KILLALL_BIN=/var/jb/usr/bin/killall \
node server.mjs
