#!/bin/bash
# Start trading (macOS): clears STOP and loads the launchd agent that runs watchdog.sh.
d="$(cd "$(dirname "$0")" && pwd)"; U="gui/$(id -u)"; PL="$HOME/Library/LaunchAgents/com.tickwise.polypaperlive.plist"
rm -f "$d/STOP"
[ -f "$PL" ] || { echo "launchd agent missing - run setup.sh first" >&2; exit 1; }
if ! pgrep -f "$d/watchdog.sh" >/dev/null; then
  launchctl bootout "$U/com.tickwise.polypaperlive" 2>/dev/null
  launchctl bootstrap "$U" "$PL" || launchctl kickstart -k "$U/com.tickwise.polypaperlive"
fi
echo started
