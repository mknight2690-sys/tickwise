#!/bin/bash
# Tickwise Voice runner (macOS): keeps tw_voice.py alive (restarts after 3 s). Serves 127.0.0.1:18896.
V="$(cd "$(dirname "$0")" && pwd)"; cd "$V"
py="$V/venv/bin/python"; [ -x "$py" ] || py="$V/../venv/bin/python"
mkdir -p "$V/data"
while true; do "$py" "$V/tw_voice.py" >> "$V/data/stdout.txt" 2>> "$V/data/stderr.txt"; sleep 3; done
