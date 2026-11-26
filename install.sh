#!/bin/bash
# batmon installer (design 5.6). Idempotent. Safe for fresh installs and upgrades.
set -euo pipefail
cd "$(dirname "$0")"
PROJECT_DIR="$(pwd)"

[ "$(uname -m)" = "arm64" ] || { echo "Apple Silicon only"; exit 1; }
command -v python3 >/dev/null || { echo "python3 required"; exit 1; }
[ "$(id -u)" -ne 0 ] || { echo "Do not run as root/sudo. The script uses sudo internally."; exit 1; }

# The daemon runs under the launchd interpreter (/usr/bin/python3 = Xcode
# CLT Python, often older than the dev venv). Compile and import batmond with
# THAT interpreter before installing so syntax/annotation regressions fail here,
# never in a launchd crash-loop.
DAEMON_PY="/usr/bin/python3"
if [ -x "$DAEMON_PY" ]; then
  echo "== daemon syntax & import check ($("$DAEMON_PY" -V 2>&1)) =="
  "$DAEMON_PY" -m compileall -q batmond || {
    echo "batmond does not compile under $DAEMON_PY (the launchd interpreter)."
    echo "Fix syntax before installing - the daemon would crash-loop otherwise."
    exit 1
  }
  PYTHONPATH="$PROJECT_DIR" "$DAEMON_PY" -c "import batmond.__main__" || {
    echo "batmond failed to import under $DAEMON_PY."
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
  # Apple's Xcode/CLT python3 (3.9) is not enough: the web code needs 3.10+,
  # and its old pip picks the yanked pyobjc-core 12.0 sdist, which fails to
  # compile with current clang (-Wdefault-const-init-var-unsafe).
  echo "batmon-web and the menu bar app need Python 3.10+ in a permanent location."
  echo "Found only: $(python3 -V 2>&1) at $(command -v python3)"
  echo "Install one of these, then rerun ./install.sh (an old .venv is replaced automatically):"
  echo "  Homebrew:   brew install python"
  echo "  python.org: https://www.python.org/downloads/macos/"
  echo "  uv:         curl -LsSf https://astral.sh/uv/install.sh | sh && ~/.local/bin/uv python install 3.13"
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

# Logs live outside /tmp: macOS periodically deletes /tmp files.
LOG_DIR="$HOME/Library/Logs/batmon"
STAMP="$(date +%Y%m%d-%H%M%S)"

echo "== root install (password once) =="
sudo bash -s "$PROJECT_DIR" "$USER" "$LOG_DIR" "$(id -u):$(id -g)" "$STAMP" <<'ROOT'
set -euo pipefail
PROJECT_DIR="$1"
CALLING_USER="$2"
LOG_DIR="$3"
LOG_OWNER="$4"
STAMP="$5"
DB="/usr/local/var/batmon/batmon.db"
BACKUP_DIR="/usr/local/var/batmon/backups"

mkdir -p /usr/local/var/batmon "$BACKUP_DIR" /usr/local/var/batmon/ipc
chown root:staff /usr/local/var/batmon "$BACKUP_DIR"
chmod 0775 /usr/local/var/batmon
chmod 0755 "$BACKUP_DIR"
chown "$CALLING_USER":staff /usr/local/var/batmon/ipc
chmod 0700 /usr/local/var/batmon/ipc

if [ -f "$DB" ] && [ -x /usr/bin/sqlite3 ]; then
  BACKUP_FILE="$BACKUP_DIR/batmon-$STAMP.db"
  /usr/bin/sqlite3 "$DB" ".backup '$BACKUP_FILE'"
  chmod 0644 "$BACKUP_FILE"
  # Retain only the 3 most recent automatic upgrade backups.
  ls -1t "$BACKUP_DIR"/batmon-*.db 2>/dev/null | tail -n +4 | xargs rm -f 2>/dev/null || true
fi

# Atomic stage & swap with rollback: daemon never runs from user-writable dir.
STAGE="/usr/local/libexec/batmon.stage"
PREV="/usr/local/libexec/batmon.prev"
rm -rf "$STAGE" "$PREV"
mkdir -p "$STAGE"
cp -R "$PROJECT_DIR/batmond" "$STAGE/batmond"
chown -R root:wheel "$STAGE"
find "$STAGE" -type d -exec chmod 0755 {} +
find "$STAGE" -type f -exec chmod 0644 {} +

cp "$PROJECT_DIR/launchd/com.dmpi.batmond.plist" /Library/LaunchDaemons/
chown root:wheel /Library/LaunchDaemons/com.dmpi.batmond.plist
chmod 0644 /Library/LaunchDaemons/com.dmpi.batmond.plist

launchctl bootout system/com.dmpi.batmond 2>/dev/null || true
sleep 1
if [ -d /usr/local/libexec/batmon ]; then
  mv /usr/local/libexec/batmon "$PREV"
fi
mv "$STAGE" /usr/local/libexec/batmon

launchctl enable system/com.dmpi.batmond
if ! launchctl bootstrap system /Library/LaunchDaemons/com.dmpi.batmond.plist; then
  echo "Collector bootstrap failed; restoring previous /usr/local/libexec/batmon..."
  rm -rf /usr/local/libexec/batmon
  if [ -d "$PREV" ]; then
    mv "$PREV" /usr/local/libexec/batmon
    launchctl bootstrap system /Library/LaunchDaemons/com.dmpi.batmond.plist || true
  fi
  exit 1
fi
rm -rf "$PREV"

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

render_plist() {
  "$WEB_PY" - "$1" "$2" "$PROJECT_DIR" "$LOG_DIR" <<'PY'
import sys
from pathlib import Path
from xml.sax.saxutils import escape

src, dst, proj, log_dir = sys.argv[1:5]
text = Path(src).read_text(encoding="utf-8")
text = text.replace("@PROJECT_DIR@", escape(proj)).replace("@LOG_DIR@", escape(log_dir))
Path(dst).write_text(text, encoding="utf-8")
PY
}

echo "== user agent (web) =="
mkdir -p ~/Library/LaunchAgents "$LOG_DIR"
render_plist launchd/com.dmpi.batmon-web.plist.template ~/Library/LaunchAgents/com.dmpi.batmon-web.plist
launchctl bootout "gui/$(id -u)/com.dmpi.batmon-web" 2>/dev/null || true
sleep 1
launchctl enable "gui/$(id -u)/com.dmpi.batmon-web"
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/com.dmpi.batmon-web.plist

echo "== GUI menu app (batmon-ui) =="
render_plist launchd/com.dmpi.batmon-ui.plist.template ~/Library/LaunchAgents/com.dmpi.batmon-ui.plist
launchctl bootout "gui/$(id -u)/com.dmpi.batmon-ui" 2>/dev/null || true
sleep 1
launchctl enable "gui/$(id -u)/com.dmpi.batmon-ui"
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/com.dmpi.batmon-ui.plist

echo "Done. Dashboard: http://127.0.0.1:8899/#report"
