#!/usr/bin/env bash
# Single-container entrypoint: real Chrome (headful under Xvfb, VNC, CDP) + the app.
# Runs as uid 1000 so Chrome keeps its sandbox and shares paths with the agent.
set -euo pipefail

PROFILE_DIR="${CHROME_PROFILE_DIR:-/app/data/chrome-profile}"
mkdir -p "$PROFILE_DIR" /tmp/.X11-unix
chmod 1777 /tmp/.X11-unix 2>/dev/null || true
# clean locks left by an unclean restart
rm -f "$PROFILE_DIR"/Singleton* "$PROFILE_DIR"/.com.google.Chrome.* 2>/dev/null || true
rm -f "/tmp/.X${DISPLAY#:}-lock" /tmp/.X11-unix/X"${DISPLAY#:}" 2>/dev/null || true

echo "[app] starting Xvfb on $DISPLAY"
Xvfb "$DISPLAY" -screen 0 1280x900x24 -ac +extension RANDR &

for _ in $(seq 1 40); do
    if xdpyinfo -display "$DISPLAY" >/dev/null 2>&1; then break; fi
    sleep 0.25
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CHROME_SUPERVISOR="${CHROME_SUPERVISOR:-$SCRIPT_DIR/chrome-supervisor.sh}"
if [ ! -x "$CHROME_SUPERVISOR" ]; then
    CHROME_SUPERVISOR="/usr/local/bin/chrome-supervisor.sh"
fi

echo "[app] launching supervised Chrome (sandbox enabled, CDP 127.0.0.1:9222)"
"$CHROME_SUPERVISOR" &
CHROME_SUPERVISOR_PID=$!

echo "[app] starting x11vnc on 5900 and noVNC on 6080"
x11vnc -display "$DISPLAY" -forever -shared -nopw -rfbport 5900 >/dev/null 2>&1 &
websockify --web=/usr/share/novnc 6080 localhost:5900 >/dev/null 2>&1 &

echo "[app] launching: $*"
exec "$@"
