#!/bin/bash
# macOS watchdog (same rules as watchdog.ps1): keeps the engine alive, waits out geoblock/VPN drops,
# never (re)starts inside the 15-80 s entry zone, and never runs two engines at once.
d="$(cd "$(dirname "$0")" && pwd)"; cd "$d"
py="$d/venv/bin/python"
export SSL_CERT_FILE="$("$py" -c 'import certifi;print(certifi.where())' 2>/dev/null)"
L() { echo "$(date '+%Y-%m-%d %H:%M:%S') watchdog: $*" >> "$d/watchdog.log"; }
in_zone() { local into=$(( $(date +%s) % 300 )); [ $into -ge 215 ] && [ $into -le 288 ]; }
venue_us() { grep -Eiq '"VENUE"[[:space:]]*:[[:space:]]*"[[:space:]]*(us|usa|polymarket[ .]us)[[:space:]]*"' "$d/config.json" 2>/dev/null; }
# Polymarket US (VENUE=us): no polymarket.com geoblock and no VPN - just wait until the US exchange is reachable.
geo_ok() { local j; if venue_us; then curl -sf -m 8 -o /dev/null 'https://gateway.polymarket.us/v1/markets?limit=1'; return; fi
  j=$(curl -s -m 8 https://polymarket.com/api/geoblock) || return 1; echo "$j" | grep -Eq '"blocked"[[:space:]]*:[[:space:]]*false'; }
alive() { [ -n "$1" ] && kill -0 "$1" 2>/dev/null; }
start_engine() {
  local n=0
  until geo_ok; do [ $((n % 12)) -eq 0 ] && L "geoblocked or offline (VPN down?) - waiting before start"; n=$((n+1)); sleep 5; [ -f "$d/STOP" ] && return; done
  while in_zone; do sleep 1; done
  L "starting engine"
  # caffeinate -i keeps the Mac from idle-sleeping while the engine runs (display can still sleep)
  script=engine.py; "$py" -c "import json,sys; sys.exit(0 if json.load(open('$d/config.json')).get('STRATEGY')=='late80' else 1)" 2>/dev/null && script=paper80.py
  nohup /usr/bin/caffeinate -i "$py" "$script" >> "$d/engine_stdout.txt" 2>> "$d/engine_stderr.txt" < /dev/null &
}
echo $$ > "$d/watchdog.pid"
while true; do
  P=$(cat "$d/engine.pid" 2>/dev/null)
  if [ -f "$d/STOP" ]; then
    if alive "$P"; then kill -9 "$P" 2>/dev/null; L "STOP file -> engine stopped"; fi
    sleep 2; continue
  fi
  [ -f "$d/LIVE_REFUSED.txt" ] && { sleep 15; continue; }
  isalive=0; young=0
  if alive "$P"; then isalive=1; [ $(( $(date +%s) - $(stat -f %m "$d/engine.pid" 2>/dev/null || echo 0) )) -lt 90 ] && young=1; fi
  age=999; [ -f "$d/heartbeat.json" ] && age=$(( $(date +%s) - $(stat -f %m "$d/heartbeat.json") ))
  stuck=0; [ $isalive = 1 ] && [ $age -gt 120 ] && [ $young = 0 ] && stuck=1
  if [ $isalive = 0 ] || [ $stuck = 1 ]; then
    if [ $isalive = 0 ] && in_zone; then L "engine down, waiting for safe moment (signal zone)"; while in_zone; do sleep 1; done; fi
    if [ $stuck = 1 ] && in_zone && [ $age -lt 180 ]; then L "defer restart, in signal zone age=${age}s"; sleep 5; continue; fi
    if [ $stuck = 1 ]; then kill -9 "$P" 2>/dev/null; sleep 0.4; fi
    start_engine; sleep 5
  fi
  sleep 5
done
