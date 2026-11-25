#!/bin/bash
# batmon installer (design 5.6). Idempotent. sudo required once.
set -euo pipefail
cd "$(dirname "$0")"
PROJECT_DIR="$(pwd)"

[ "$(uname -m)" = "arm64" ] || { echo "Apple Silicon only"; exit 1; }
command -v python3 >/dev/null || { echo "python3 required"; exit 1; }
[ "$(id -u)" -ne 0 ] || { echo "Do not run as root/sudo. The script uses sudo internally."; exit 1; }

# The daemon runs under the launchd interpreter (/usr/bin/python3 = Xcode
# CLT Python, often older than the dev venv). Compile batmond with THAT
# interpreter before installing so PEP 604 / walrus / f-string regressions
# fail here, not silently in a launchd crash-loop.
DAEMON_PY="/usr/bin/python3"
if [ -x "$DAEMON_PY" ]; then
  echo "== daemon syntax check ($("$DAEMON_PY" -V 2>&1)) =="
  "$DAEMON_PY" -m compileall -q batmond || {
    echo "batmond does not compile under $DAEMON_PY (the launchd interpreter)."
    echo "Fix syntax before installing - the daemon would crash-loop otherwise."
    exit 1
  }
fi

echo "== venv (web & menu bar) =="
choose_web_python() {
  local cand real ver_ok
  for cand in \
    "$PROJECT_DIR/.venv/bin/python" \
    "$HOME/.local/bin/python3.13" \
    "$HOME/.local/bin/python3.12" \
    "$HOME/.local/bin/python3" \
    "/opt/homebrew/bin/python3" \
    "/usr/local/bin/python3" \
    "$(command -v python3 || true)"; do
    [ -n "$cand" ] && [ -x "$cand" ] || continue
    real="$("$cand" -c 'import os,sys; print(os.path.realpath(sys.executable))' 2>/dev/null || true)"
    [ -n "$real" ] && [ -x "$real" ] || continue
    case "$real" in
      /tmp/*|/private/tmp/*|/var/folders/*|/private/var/folders/*)
        # Never bind a LaunchAgent venv to a temporary directory wiped on reboot.
        continue
        ;;
    esac
    ver_ok="$("$real" -c 'import sys; print(int(sys.version_info >= (3, 10)))' 2>/dev/null || echo 0)"
    if [ "$ver_ok" = "1" ]; then
      echo "$real"
      return 0
    fi
  done
  return 1
}

WEB_PY="$(choose_web_python || true)"
if [ -z "$WEB_PY" ] && command -v uv >/dev/null 2>&1; then
  uv python install 3.13
  WEB_PY="$(choose_web_python || true)"
fi
[ -n "$WEB_PY" ] || {
  echo "Python 3.10+ in a permanent path is required for batmon-web (found only $(python3 -V 2>&1))."
  echo "Install Python 3.11+ via Homebrew or uv ('uv python install 3.13') and rerun ./install.sh."
  exit 1
}
echo "Using persistent web Python: $WEB_PY ($("$WEB_PY" -V 2>&1))"
if [ ! -x .venv/bin/python ] || [ "$(.venv/bin/python -c 'import os,sys; print(os.path.realpath(sys.executable))' 2>/dev/null || true)" != "$WEB_PY" ]; then
  rm -rf .venv
  if command -v uv >/dev/null 2>&1; then
    uv venv --python "$WEB_PY" .venv
  else
    "$WEB_PY" -m venv .venv
  fi
fi
if [ -x .venv/bin/pip ]; then
  .venv/bin/pip install -q -r requirements.txt
elif command -v uv >/dev/null 2>&1; then
  uv pip install --python .venv/bin/python -q -r requirements.txt
fi

# Logs live outside /tmp: macOS periodically deletes /tmp files, which lost
# the web traceback once while the process still held the log open.
LOG_DIR="$HOME/Library/Logs/batmon"

echo "== root install (password once) =="
sudo bash -s "$PROJECT_DIR" "$USER" "$LOG_DIR" "$(id -u):$(id -g)" <<'ROOT'
set -euo pipefail
PROJECT_DIR="$1"
CALLING_USER="$2"
LOG_DIR="$3"
LOG_OWNER="$4"
mkdir -p /usr/local/var/batmon
chown root:staff /usr/local/var/batmon
chmod 0775 /usr/local/var/batmon
mkdir -p /usr/local/var/batmon/ipc
chown "$CALLING_USER":staff /usr/local/var/batmon/ipc
chmod 0700 /usr/local/var/batmon/ipc
# Root-owned code copy: the daemon must NEVER run from the user-writable
# project dir (privilege escalation - design section 7).
rm -rf /usr/local/libexec/batmon
mkdir -p /usr/local/libexec/batmon
cp -R "$PROJECT_DIR/batmond" /usr/local/libexec/batmon/batmond
chown -R root:wheel /usr/local/libexec/batmon
find /usr/local/libexec/batmon -type d -exec chmod 0755 {} +
find /usr/local/libexec/batmon -type f -exec chmod 0644 {} +
cp "$PROJECT_DIR/launchd/com.dmpi.batmond.plist" /Library/LaunchDaemons/
chown root:wheel /Library/LaunchDaemons/com.dmpi.batmond.plist
chmod 0644 /Library/LaunchDaemons/com.dmpi.batmond.plist
launchctl bootout system/com.dmpi.batmond 2>/dev/null || true
sleep 1
launchctl enable system/com.dmpi.batmond
launchctl bootstrap system /Library/LaunchDaemons/com.dmpi.batmond.plist
# Bound the launchd stdout/stderr logs: a crash loop appends a traceback per
# spawn. newsyslog runs hourly; N = no process to signal (each respawn
# reopens the fresh file).
cat > /etc/newsyslog.d/batmon.conf <<CONF
# logfilename                             [owner:group] mode count size(KB) when flags
$LOG_DIR/batmon-web.log                   $LOG_OWNER    644  3     1024     *    N
$LOG_DIR/batmon-ui.out                    $LOG_OWNER    644  3     1024     *    N
$LOG_DIR/batmon-ui.err                    $LOG_OWNER    644  3     1024     *    N
/usr/local/var/batmon/batmond.out.log     root:staff    644  3     1024     *    N
CONF
chown root:wheel /etc/newsyslog.d/batmon.conf
chmod 0644 /etc/newsyslog.d/batmon.conf
ROOT

echo "== user agent (web) =="
mkdir -p ~/Library/LaunchAgents "$LOG_DIR"
sed -e "s|@PROJECT_DIR@|$PROJECT_DIR|g" -e "s|@LOG_DIR@|$LOG_DIR|g" \
  launchd/com.dmpi.batmon-web.plist.template \
  > ~/Library/LaunchAgents/com.dmpi.batmon-web.plist
launchctl bootout "gui/$(id -u)/com.dmpi.batmon-web" 2>/dev/null || true
sleep 1
launchctl enable "gui/$(id -u)/com.dmpi.batmon-web"
launchctl bootstrap "gui/$(id -u)" \
  ~/Library/LaunchAgents/com.dmpi.batmon-web.plist

echo "== GUI menu app (batmon-ui) =="
mkdir -p ~/Library/LaunchAgents
sed -e "s|@PROJECT_DIR@|$PROJECT_DIR|g" -e "s|@LOG_DIR@|$LOG_DIR|g" \
  launchd/com.dmpi.batmon-ui.plist.template \
  > ~/Library/LaunchAgents/com.dmpi.batmon-ui.plist
launchctl bootout "gui/$(id -u)/com.dmpi.batmon-ui" 2>/dev/null || true
sleep 1
launchctl enable "gui/$(id -u)/com.dmpi.batmon-ui"
launchctl bootstrap "gui/$(id -u)" \
  ~/Library/LaunchAgents/com.dmpi.batmon-ui.plist

echo "Done. Dashboard: http://127.0.0.1:8899"
