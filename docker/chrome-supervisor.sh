#!/usr/bin/env bash
# Supervise the single real Chrome: clean stale profile locks, launch it and
# relaunch whenever it exits. The app's shared CDP session layer talks to it on
# 127.0.0.1:9222; the profile stays the single durable source of truth.
set -u

PROFILE_DIR="${CHROME_PROFILE_DIR:-/app/data/chrome-profile}"
CHROME_BIN="${CHROME_BIN:-google-chrome}"
LOG_FILE="${CHROME_LOG:-/tmp/chrome.log}"
LOG_MAX_BYTES="${CHROME_LOG_MAX_BYTES:-5242880}"
RESTART_DELAY="${CHROME_RESTART_DELAY:-1}"

mkdir -p "$PROFILE_DIR" "$(dirname "$LOG_FILE")" 2>/dev/null || true

rotate_log() {
    [ -f "$LOG_FILE" ] || return 0
    local size keep
    size=$(wc -c < "$LOG_FILE" 2>/dev/null | tr -d '[:space:]')
    size="${size:-0}"
    case "$size" in
        ''|*[!0-9]*) return 0 ;;
    esac
    if [ "$size" -ge "$LOG_MAX_BYTES" ]; then
        keep=$(( LOG_MAX_BYTES / 2 ))
        [ "$keep" -lt 1 ] && keep=1
        tail -c "$keep" "$LOG_FILE" > "$LOG_FILE.tmp" 2>/dev/null || : > "$LOG_FILE.tmp"
        mv -f "$LOG_FILE.tmp" "$LOG_FILE" 2>/dev/null || true
    fi
}

CHROME_PID=""
terminate() {
    if [ -n "$CHROME_PID" ] && kill -0 "$CHROME_PID" 2>/dev/null; then
        kill "$CHROME_PID" 2>/dev/null || true
        wait "$CHROME_PID" 2>/dev/null || true
    fi
    exit 0
}
trap terminate TERM INT

while true; do
    rotate_log
    # clean stale Singleton locks left by an unclean restart before each launch
    rm -f "$PROFILE_DIR"/Singleton* "$PROFILE_DIR"/.com.google.Chrome.* 2>/dev/null || true
    printf '[chrome-supervisor] launching %s (CDP 127.0.0.1:9222)\n' "$CHROME_BIN" >> "$LOG_FILE" 2>/dev/null || true
    "$CHROME_BIN" \
        --user-data-dir="$PROFILE_DIR" \
        --profile-directory=Default \
        --password-store=basic \
        --remote-debugging-address=127.0.0.1 \
        --remote-debugging-port=9222 \
        --no-first-run \
        --no-default-browser-check \
        --noerrdialogs \
        --test-type \
        --hide-crash-restore-bubble \
        --disable-session-crashed-bubble \
        --disable-dev-shm-usage \
        --disable-gpu \
        --disable-features=IsolateOrigins,site-per-process,Translate \
        --disable-blink-features=AutomationControlled \
        --window-size=1280,900 \
        --lang=fr-FR \
        about:blank >> "$LOG_FILE" 2>&1 &
    CHROME_PID=$!
    wait "$CHROME_PID"
    status=$?
    CHROME_PID=""
    printf '[chrome-supervisor] Chrome exited (status %s), restarting in %ss\n' \
        "$status" "$RESTART_DELAY" >> "$LOG_FILE" 2>/dev/null || true
    rotate_log
    sleep "$RESTART_DELAY"
done
