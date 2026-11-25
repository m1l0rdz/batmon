#!/bin/bash
# Reverses install.sh. Keeps the SQLite database unless --purge is passed.
set -euo pipefail
ARG="${1:-}"

if [ "$#" -gt 1 ] || { [ -n "$ARG" ] && [ "$ARG" != "--purge" ] && [ "$ARG" != "--help" ] && [ "$ARG" != "-h" ]; }; then
  echo "Usage: ./uninstall.sh [--purge]"
  echo "  (no args)  Remove background services and collector; keep /usr/local/var/batmon/batmon.db"
  echo "  --purge    Also permanently delete collected SQLite history and service logs"
  exit 1
fi

if [ "$ARG" = "--help" ] || [ "$ARG" = "-h" ]; then
  echo "Usage: ./uninstall.sh [--purge]"
  exit 0
fi

[ "$(id -u)" -ne 0 ] || { echo "Run as your normal user; sudo is requested internally."; exit 1; }

launchctl bootout "gui/$(id -u)/com.dmpi.batmon-web" 2>/dev/null || true
rm -f ~/Library/LaunchAgents/com.dmpi.batmon-web.plist

launchctl bootout "gui/$(id -u)/com.dmpi.batmon-ui" 2>/dev/null || true
rm -f ~/Library/LaunchAgents/com.dmpi.batmon-ui.plist

sudo bash -s "$ARG" <<'ROOT'
set -euo pipefail
PURGE="$1"
launchctl bootout system/com.dmpi.batmond 2>/dev/null || true
rm -f /Library/LaunchDaemons/com.dmpi.batmond.plist
rm -rf /usr/local/libexec/batmon /usr/local/libexec/batmon.stage /usr/local/libexec/batmon.prev
rm -f /etc/newsyslog.d/batmon.conf
if [ "$PURGE" = "--purge" ]; then
  rm -rf /usr/local/var/batmon
  echo "Database and backups removed."
else
  echo "Database kept at /usr/local/var/batmon (pass --purge to remove)."
fi
ROOT

if [ "$ARG" = "--purge" ]; then
  rm -rf ~/Library/Logs/batmon
fi

echo "Done."
