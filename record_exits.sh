#!/bin/zsh
# Records why Cheapshot closes (exit, kill, crash, jetsam, watchdog) from the phone's system log
# into logs/syslog-cheapshot.log. Keeps reconnecting when the phone drops off (Wi-Fi, restart).
# Start: nohup ./record_exits.sh >/dev/null 2>&1 &     Stop: pkill -f record_exits.sh
cd "$(dirname "$0")"
PY=../bot/.venv/bin/python
mkdir -p logs
while true; do
  echo "$(date '+%Y-%m-%d %H:%M:%S') recorder: listening" >> logs/syslog-cheapshot.log
  "$PY" -m pymobiledevice3 syslog live -mi cheapshot 2>/dev/null \
    | grep --line-buffered -iE 'exit|terminat|kill|crash|jetsam|watchdog|signal|abort|quit|suspend|background|foreground' \
    | grep --line-buffered -viE 'jetsam priority|Ignoring file' \
    >> logs/syslog-cheapshot.log
  sleep 10
done
