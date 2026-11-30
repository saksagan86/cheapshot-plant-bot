#!/bin/zsh
# Records why Cheapshot closes (exit, kill, crash, jetsam, watchdog) from the phone's system log
# into logs/syslog-cheapshot.log. Keeps reconnecting when the phone drops off (Wi-Fi, restart).
# Start: nohup ./record_exits.sh >/dev/null 2>&1 &     Stop: pkill -f record_exits.sh
cd "$(dirname "$0")"
PY=../bot/.venv/bin/python
mkdir -p logs
connected=1   # write "listening"/"phone gone" only when that changes, not every 10 s
while true; do
  start=$(date +%s)
  [ $connected = 1 ] && echo "$(date '+%Y-%m-%d %H:%M:%S') recorder: listening" >> logs/syslog-cheapshot.log
  udid=$("$PY" device.py udid 2>/dev/null)   # the farm phone only (iPhone 11)
  [ -n "$udid" ] && "$PY" -m pymobiledevice3 syslog live --udid "$udid" -mi cheapshot 2>/dev/null \
    | grep --line-buffered -iE 'exit|terminat|kill|crash|jetsam|watchdog|signal|abort|quit|suspend|foreground' \
    | grep --line-buffered -viE 'jetsam priority|Ignoring file|background task|Background Assertion|RBSLegacyAttribute|Haptic' \
    >> logs/syslog-cheapshot.log
  if [ $(( $(date +%s) - start )) -gt 30 ]; then
    connected=1   # it was listening for a while: the next start gets a line again
  elif [ $connected = 1 ]; then
    echo "$(date '+%Y-%m-%d %H:%M:%S') recorder: phone not reachable, retrying every 10 s" >> logs/syslog-cheapshot.log
    connected=0
  fi
  sleep 10
done
