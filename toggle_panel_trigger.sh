#!/usr/bin/env bash
# A running instance (the daemon, or a --once panel that's still open) gets the
# toggle; with none running, start a one-shot panel that exits when hidden.
PID=$(pgrep -f "^(/usr/bin/)?python3 [^ ]*notepanel/main\.py")
if [ -n "$PID" ]; then
    kill -SIGUSR1 "$PID"
else
    setsid -f /usr/bin/python3 "$(dirname "$(readlink -f "$0")")/main.py" --once >/dev/null 2>&1
fi
