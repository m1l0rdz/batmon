"""IPC Command Processor for batmond.
Scans the spool directory safely (no symlink following, bounded size, strict schema)
and executes whitelisted pending commands.
"""
from __future__ import annotations

import glob
import json
import logging
import os
import stat
from typing import Any, Dict, Optional

from batmond import db as db_mod

SPOOL_DIR = "/usr/local/var/batmon/ipc"
MAX_CMD_BYTES = 4096
log = logging.getLogger("batmond")


def _read_safe_json(filepath: str) -> Optional[dict]:
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(filepath, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size <= 0 or st.st_size > MAX_CMD_BYTES:
            log.warning("Refusing non-regular or oversized IPC file: %s", filepath)
            return None
        raw = os.read(fd, MAX_CMD_BYTES + 1)
        if len(raw) > MAX_CMD_BYTES:
            return None
        payload = json.loads(raw.decode("utf-8"))
        return payload if isinstance(payload, dict) else None
    finally:
        os.close(fd)


def process_commands(conn, spool_dir: Optional[str] = None) -> None:
    """Scans the IPC spool directory and executes validated commands."""
    target_dir = spool_dir or SPOOL_DIR
    if not os.path.isdir(target_dir) or os.path.islink(target_dir):
        return

    pattern = os.path.join(target_dir, "cmd_*.json")
    for filepath in sorted(glob.glob(pattern)):
        try:
            if os.path.islink(filepath):
                log.warning("Refusing symlinked IPC file: %s", filepath)
                continue
            payload = _read_safe_json(filepath)
            if payload is None:
                continue
            cmd = payload.get("cmd")
            args = payload.get("args")
            if isinstance(cmd, str) and isinstance(args, dict):
                _dispatch(conn, cmd, args)
        except Exception as e:
            log.error("Failed to process IPC command %s: %s", filepath, e)
        finally:
            try:
                os.unlink(filepath)
            except OSError:
                pass


def _dispatch(conn, cmd: str, args: Dict[str, Any]) -> None:
    if cmd == "lpm":
        enabled = args.get("enabled")
        if not isinstance(enabled, bool):
            log.warning("Invalid lpm enabled arg: %r", enabled)
            return
        val = "1" if enabled else "0"
        from batmond import lpm
        lpm.set_low_power_mode(enabled)
        db_mod.set_state(conn, "lpm", val)
        conn.commit()

    elif cmd == "auto_lpm_threshold":
        pct = args.get("pct")
        if not isinstance(pct, int) or isinstance(pct, bool) or not (0 <= pct <= 100):
            log.warning("Invalid auto_lpm_threshold pct arg: %r", pct)
            return
        db_mod.set_state(conn, "auto_lpm_threshold", str(pct))
        conn.commit()
        log.info("Set auto_lpm_threshold to %s", pct)

    else:
        log.warning("Unknown IPC command: %s", cmd)
