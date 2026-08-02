#!/bin/sh
# Local (macOS) watchdog for the Campsite Watch LaunchAgent.
#
# Run from cron every minute. Restarts the watcher only after two
# consecutive failed health checks (~2 minutes), which covers:
#   - a dead process whose launchd respawn was pended as "inefficient"
#   - a hung process that still exists but no longer serves /api/health
# A single slow poll never triggers a restart, and a booting process
# gets a full cycle of grace.
#
# On the NAS this role is played by the Docker healthcheck + supervisor;
# this script is for the Mac prototype phase only.

LABEL="com.campsite-watch.api"
URL="http://127.0.0.1:8765/api/health"
STATE="${TMPDIR:-/tmp}/campsite-watch-watchdog.fails"
LOG="$HOME/Library/Logs/campsite-watch-watchdog.log"

if curl -sf -m 8 "$URL" >/dev/null 2>&1; then
    rm -f "$STATE"
    exit 0
fi

fails=$(cat "$STATE" 2>/dev/null || echo 0)
fails=$((fails + 1))
echo "$fails" > "$STATE"

if [ "$fails" -lt 2 ]; then
    exit 0
fi

echo "$(date '+%Y-%m-%d %H:%M:%S') health failed x$fails — restarting $LABEL" >> "$LOG"
/bin/launchctl kickstart -k "gui/$(id -u)/$LABEL" >> "$LOG" 2>&1
rm -f "$STATE"
