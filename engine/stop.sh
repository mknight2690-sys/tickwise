#!/bin/bash
# STOP trading (macOS): blocks restarts, unloads the launchd agent, kills watchdog + engine. Open positions stay in the wallet.
d="$(cd "$(dirname "$0")" && pwd)"
touch "$d/STOP"
launchctl bootout "gui/$(id -u)/com.tickwise.polypaperlive" 2>/dev/null
pkill -f "$d/watchdog.sh" 2>/dev/null
P=$(cat "$d/engine.pid" 2>/dev/null); [ -n "$P" ] && kill -9 "$P" 2>/dev/null
pkill -f "$d/engine.py" 2>/dev/null; pkill -f "^$d/venv/bin/python engine.py" 2>/dev/null
echo "stopped (STOP file created, agent unloaded). To resume: press Start in Tickwise or run start.sh"
