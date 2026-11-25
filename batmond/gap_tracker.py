"""Deterministic collection-gap and battery standby sleep-window tracker.

Uses macOS CLOCK_UPTIME_RAW (which pauses while the kernel sleeps) together with
kern.boottime and collector PID to distinguish system sleep, system reboot,
service restart, and awake collector stalls without guessing from logs.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from typing import Optional

from batmond.intervals import MAX_GAP_SEC

MIN_SLEEP_CORROBORATION_SEC = 60
MIN_SLEEP_WINDOW_SEC = 1800
_BOOTTIME_RE = re.compile(r"sec\s*=\s*(\d+)")
_CACHED_BOOT_TS: Optional[int] = None


def read_boot_ts() -> Optional[int]:
    global _CACHED_BOOT_TS
    if _CACHED_BOOT_TS is not None:
        return _CACHED_BOOT_TS
    try:
        out = subprocess.check_output(
            ["/usr/sbin/sysctl", "-n", "kern.boottime"],
            timeout=3,
            stderr=subprocess.DEVNULL,
        ).decode("utf-8", errors="replace")
        m = _BOOTTIME_RE.search(out)
        if m:
            _CACHED_BOOT_TS = int(m.group(1))
            return _CACHED_BOOT_TS
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return None


def read_uptime_raw() -> float:
    clk = getattr(time, "CLOCK_UPTIME_RAW", None)
    if clk is not None:
        try:
            return float(time.clock_gettime(clk))
        except OSError:
            pass
    return float(time.monotonic())


def read_clock_snapshot() -> dict:
    return {
        "uptime_sec": read_uptime_raw(),
        "boot_ts": read_boot_ts(),
        "pid": os.getpid(),
    }


class GapTracker:
    def observe(
        self,
        conn,
        sample,
        uptime_sec: Optional[float] = None,
        boot_ts: Optional[int] = None,
        pid: Optional[int] = None,
    ) -> Optional[dict]:
        row = conn.execute(
            "SELECT value FROM state WHERE key='gap_tracker_last'"
        ).fetchone()
        prev = json.loads(row[0]) if row else None
        if uptime_sec is None or pid is None:
            snap = read_clock_snapshot()
            if uptime_sec is None:
                uptime_sec = snap["uptime_sec"]
            if boot_ts is None:
                boot_ts = snap["boot_ts"]
            if pid is None:
                pid = snap["pid"]

        cur = {
            "ts": int(sample.ts),
            "soc": float(sample.soc_pct),
            "on_ac": bool(sample.on_ac),
            "uptime_sec": float(uptime_sec),
            "boot_ts": int(boot_ts) if boot_ts is not None else None,
            "pid": int(pid),
        }

        event: Optional[dict] = None
        if prev is not None and cur["ts"] > prev["ts"]:
            wall_dt = cur["ts"] - prev["ts"]
            if wall_dt > MAX_GAP_SEC:
                prev_boot = prev.get("boot_ts")
                cur_boot = cur.get("boot_ts")
                prev_up = prev.get("uptime_sec")
                sleep_sec: Optional[int] = None
                if prev_boot is not None and cur_boot is not None and prev_boot != cur_boot:
                    kind = "system_reboot"
                else:
                    if prev_up is not None and cur["uptime_sec"] >= prev_up:
                        awake_dt = cur["uptime_sec"] - prev_up
                        sleep_sec = max(0, int(round(wall_dt - awake_dt)))
                    if sleep_sec is not None and sleep_sec >= MIN_SLEEP_CORROBORATION_SEC:
                        kind = "system_sleep"
                    elif prev.get("pid") != cur["pid"]:
                        kind = "service_restart"
                    else:
                        kind = "collector_stall"

                event = {
                    "start_ts": prev["ts"],
                    "end_ts": cur["ts"],
                    "duration_sec": wall_dt,
                    "kind": kind,
                    "sleep_sec": sleep_sec,
                    "soc_start": prev.get("soc"),
                    "soc_end": cur["soc"],
                }
                conn.execute(
                    "INSERT OR REPLACE INTO gap_events("
                    "start_ts, end_ts, duration_sec, kind, sleep_sec, soc_start, soc_end, detail_json"
                    ") VALUES (?,?,?,?,?,?,?,?)",
                    (
                        event["start_ts"],
                        event["end_ts"],
                        event["duration_sec"],
                        event["kind"],
                        event["sleep_sec"],
                        event["soc_start"],
                        event["soc_end"],
                        None,
                    ),
                )

                if (
                    kind == "system_sleep"
                    and sleep_sec is not None
                    and sleep_sec >= MIN_SLEEP_WINDOW_SEC
                    and not prev.get("on_ac")
                    and not cur["on_ac"]
                    and prev.get("soc") is not None
                ):
                    soc_drop = max(0.0, float(prev["soc"]) - cur["soc"])
                    pct_per_hour = soc_drop / (sleep_sec / 3600.0)
                    cap_mah = getattr(sample, "design_capacity_mah", None) or 6000.0
                    wh_est = (soc_drop / 100.0) * (float(cap_mah) / 1000.0) * 11.4
                    dark_wake_count = 0
                    top_reason = None
                    if soc_drop >= 2.0:
                        try:
                            from batmond.parsers.pmset_log import parse_pmset_log
                            wakes = parse_pmset_log(prev["ts"], cur["ts"])
                            dark_wake_count = len(wakes)
                            if wakes:
                                primary = max(wakes, key=lambda w: w.get("duration_sec", 0))
                                top_reason = primary.get("reason") or None
                        except Exception:
                            pass
                    conn.execute(
                        "INSERT OR REPLACE INTO sleep_windows("
                        "start_ts, end_ts, wall_sec, sleep_sec, soc_start, soc_end,"
                        " pct_per_hour, wh_est, dark_wake_count, top_reason"
                        ") VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (
                            prev["ts"],
                            cur["ts"],
                            wall_dt,
                            sleep_sec,
                            prev["soc"],
                            cur["soc"],
                            pct_per_hour,
                            wh_est,
                            dark_wake_count,
                            top_reason,
                        ),
                    )

        if prev is None or cur["ts"] >= prev["ts"]:
            conn.execute(
                "INSERT OR REPLACE INTO state(key, value) VALUES ('gap_tracker_last', ?)",
                (json.dumps(cur),),
            )
        return event
