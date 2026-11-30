#!/bin/bash
# Planned engine restart (macOS): waits until out of the signal zone, then stops the engine so the watchdog restarts it.
d="$(cd "$(dirname "$0")" && pwd)"
while :; do into=$(( $(date +%s) % 300 )); { [ $into -gt 150 ] && [ $into -lt 289 ]; } || break; echo "waiting out of signal zone (tau=$((300-into)) s)"; sleep 2; done
P=$(cat "$d/engine.pid" 2>/dev/null); [ -n "$P" ] && kill -9 "$P" 2>/dev/null
echo "old engine stopped; watchdog will start the new one"
