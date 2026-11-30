#!/bin/bash
# Tickwise engine setup for macOS: creates the Python 3.12 venv, installs dependencies, writes config.json
# (PAPER mode) and registers launchd agents (com.tickwise.polypaperlive = watchdog.sh, com.tickwise.voice).
# Safe to re-run. Usage: setup.sh [--no-task] [--no-pause] [--venue us|international]
set -u
d="$(cd "$(dirname "$0")" && pwd)"; cd "$d"
NOTASK=0; NOPAUSE=0; VENUE=""; prev=""
for a in "$@"; do case "$a" in --no-task) NOTASK=1;; --no-pause) NOPAUSE=1;; --venue=*) VENUE="${a#--venue=}";; esac; [ "$prev" = "--venue" ] && VENUE="$a"; prev="$a"; done
pause() { [ "$NOPAUSE" = 1 ] || { echo; read -r -p "Press Enter to close" _; }; }
fail() { echo "ERROR: $*" >&2; pause; exit 1; }
echo "Tickwise engine setup in $d"
chmod +x "$d"/*.sh "$d"/voice/*.sh 2>/dev/null
PY=""
for c in python3.12 /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12 /Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info[:2] >= (3,11) else 1)' 2>/dev/null; then PY="$c"; break; fi
done
if [ ! -x "$d/venv/bin/python" ]; then
  if [ -n "$PY" ]; then
    echo "Creating venv with $PY..."; "$PY" -m venv "$d/venv" || fail "could not create venv"
  else
    # No Python 3.11+: use uv (Astral) to fetch a standalone CPython 3.12 into the engine folder. No admin rights needed.
    echo "Python 3.12 not found - installing a private copy with uv (no admin needed)..."
    UVD="$d/.uv"; mkdir -p "$UVD"
    if [ ! -x "$UVD/uv" ]; then
      curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR="$UVD" UV_NO_MODIFY_PATH=1 INSTALLER_NO_MODIFY_PATH=1 sh || fail "could not download uv. Install Python 3.12 from python.org and run setup.sh again."
    fi
    export UV_PYTHON_INSTALL_DIR="$d/.python"
    "$UVD/uv" venv --seed --python 3.12 "$d/venv" || fail "uv could not create the venv"
  fi
fi
echo "Installing dependencies (this can take a few minutes)..."
"$d/venv/bin/python" -m pip install --upgrade pip --quiet || fail "pip upgrade failed"
"$d/venv/bin/python" -m pip install -r "$d/requirements.txt" --quiet || fail "installing requirements failed"
"$d/venv/bin/python" -m pip install edge-tts --quiet || echo "warning: edge-tts not installed (voice announcements off)"
[ -f "$d/config.json" ] || { cp "$d/config.example.json" "$d/config.json"; echo "Wrote config.json (MODE=paper)."; }
case "$VENUE" in us|international)   # --venue us = Polymarket US (polymarket.us), international = polymarket.com
  "$d/venv/bin/python" -c "import json,sys;p=sys.argv[1];c=json.load(open(p,encoding='utf-8-sig'));c['VENUE']=sys.argv[2];json.dump(c,open(p,'w'),indent=2)" "$d/config.json" "$VENUE" && echo "Exchange set: VENUE=$VENUE";;
esac
mkdir -p "$d/live"; chmod 700 "$d/live"
if [ "$NOTASK" = 0 ]; then
  LA="$HOME/Library/LaunchAgents"; mkdir -p "$LA"
  mk() { # label script log
    cat > "$LA/$1.plist" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$1</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string><string>$2</string></array>
  <key>WorkingDirectory</key><string>$(dirname "$2")</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>AbandonProcessGroup</key><true/>
  <key>ProcessType</key><string>Interactive</string>
  <key>StandardOutPath</key><string>$3</string>
  <key>StandardErrorPath</key><string>$3</string>
</dict></plist>
PL
  }
  mk com.tickwise.polypaperlive "$d/watchdog.sh" "$d/watchdog_launchd.log"
  mk com.tickwise.voice "$d/voice/run_voice.sh" "$d/voice/launchd.log"
  launchctl bootout "gui/$(id -u)/com.tickwise.voice" 2>/dev/null
  launchctl bootstrap "gui/$(id -u)" "$LA/com.tickwise.voice.plist" 2>/dev/null || echo "warning: could not load the voice agent"
  # The trading watchdog agent is registered but only loaded when you press Start in Tickwise.
  touch "$d/STOP"
  echo "Registered launchd agents (com.tickwise.polypaperlive, com.tickwise.voice)."
fi
echo
echo "Done. Open Tickwise and press Start (paper mode, no real money)."
echo "To trade live: Vault tab -> add your Polymarket private key, then see README 'Going live'."
pause
