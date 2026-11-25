"""Read-only SQL for the API. Every function takes an open RO connection."""
import json
from datetime import datetime, timedelta
from statistics import median

from batmond.intervals import find_unobserved_spans
from batmond.sessions import integrate
from batmon_web.charge_policy import read_policy

# Pseudo-processes: real energy (kept in attribution totals) but noise in
# "what is eating my battery" lists. Hidden unless include_system is set.
# DEAD_TASKS appears in rows written before the rename to "(terminated)".
SYSTEM_APPS = ("DEAD_TASKS", "(terminated)", "kernel_task")
_SYS_PH = ",".join("?" * len(SYSTEM_APPS))


def latest_sample(conn):
    row = conn.execute(
        "SELECT ts, soc_pct, current_ma, voltage_mv, watts, is_charging,"
        " on_ac, temp_c, brightness_pct, assert_awake FROM battery_samples"
        " ORDER BY ts DESC LIMIT 1").fetchone()
    if row is None:
        return None
    keys = ["ts", "soc_pct", "current_ma", "voltage_mv", "watts",
            "is_charging", "on_ac", "temp_c", "brightness_pct",
            "assert_awake"]
    return dict(zip(keys, row))

def recent_watts(conn, now_ts, minutes=60):
    rows = conn.execute(
        "SELECT watts FROM battery_samples WHERE ts >= ? ORDER BY ts",
        (now_ts - minutes * 60,)
    ).fetchall()
    return [r[0] for r in rows]


def get_state_val(conn, key: str):
    row = conn.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return row[0] if row else None

def todays_peak_soc(conn, now_ts):
    """Highest SoC seen since local midnight. None if no samples today."""
    midnight = datetime.fromtimestamp(now_ts).replace(
        hour=0, minute=0, second=0, microsecond=0)
    row = conn.execute(
        "SELECT MAX(soc_pct) FROM battery_samples WHERE ts >= ?",
        (int(midnight.timestamp()),)).fetchone()
    return row[0] if row and row[0] is not None else None


def charge_limit_status(conn, now_ts):
    """Read the native charge-limit policy without guessing from observed SoC.

    A low observed peak does not prove that a charge limit is configured.
    powerd drops the manualChargeLimit policy on unplug, so an empty archive
    while on battery means unknown, not off.
    """
    policy = read_policy()
    holding = policy['holding']
    source = "system_policy" if holding is not None else "unavailable"
    last = latest_sample(conn)
    if holding is False and last is not None and not last["on_ac"]:
        holding, source = None, "on_battery"
    peak = todays_peak_soc(conn, now_ts)
    return {"level": policy['level'], "control": "system_settings",
            "todays_peak_soc": peak, "holding": holding, "source": source}



def forecast(conn):
    row = conn.execute(
        "SELECT value FROM state WHERE key='forecast'").fetchone()
    return json.loads(row[0]) if row else None


def top_apps_last_hour(conn, now_ts, limit=5):
    rows = conn.execute(
        "SELECT app, SUM(attributed_mwh) AS mwh FROM app_energy"
        f" WHERE ts_minute >= ? AND app NOT IN ({_SYS_PH})"
        " GROUP BY app ORDER BY mwh DESC LIMIT ?",
        (now_ts - 3600,) + SYSTEM_APPS + (limit,)).fetchall()
    return [{"app": a, "attributed_wh": m / 1000.0} for a, m in rows]


def latest_component(conn):
    row = conn.execute(
        "SELECT ts_minute, cpu_mw, gpu_mw, ane_mw, package_mw,"
        " thermal_pressure, soc_temp_c, ssd_temp_c FROM component_power"
        " ORDER BY ts_minute DESC LIMIT 1").fetchone()
    if row is None:
        return None
    return dict(zip(["ts_minute", "cpu_mw", "gpu_mw", "ane_mw",
                     "package_mw", "thermal_pressure", "soc_temp_c", "ssd_temp_c"], row))


def health_now(conn):
    row = conn.execute(
        "SELECT value FROM state WHERE key='health_now'").fetchone()
    return json.loads(row[0]) if row else None


def connected_devices(conn):
    row = conn.execute(
        "SELECT value FROM state WHERE key='connected_devices'").fetchone()
    return json.loads(row[0]) if row else []

def radio_warnings(conn):
    row = conn.execute(
        "SELECT value FROM state WHERE key='radio_warnings'").fetchone()
    return json.loads(row[0]) if row else []


def dark_wakes(conn):
    row = conn.execute(
        "SELECT value FROM state WHERE key='dark_wakes'").fetchone()
    return json.loads(row[0]) if row else []


def frequent_culprit(conn):
    # Repeat offender across the recent feed: the process appearing in the most
    # records; reported only when it shows up in >= 2 of them.
    from collections import Counter
    seen = Counter()
    for rec in dark_wakes(conn):
        for proc in {c["proc"] for c in rec.get("culprits", [])}:
            seen[proc] += 1
    if not seen:
        return None
    proc, n = seen.most_common(1)[0]
    return {"proc": proc, "n": n} if n >= 2 else None


def current_session(conn, now_ts):
    row = conn.execute(
        "SELECT kind, started, soc_start FROM sessions WHERE ended IS NULL"
        " ORDER BY started DESC LIMIT 1").fetchone()
    if row is None:
        return None
    kind, started, soc_start = row
    wh_in, wh_out, _, _ = integrate(conn, started, now_ts)
    last = conn.execute(
        "SELECT soc_pct FROM battery_samples ORDER BY ts DESC LIMIT 1"
    ).fetchone()
    return {"kind": kind, "started": started,
            "duration_sec": now_ts - started, "soc_start": soc_start,
            "soc_now": last[0] if last else None,
            "wh": wh_out if kind == "battery" else wh_in}


def _has_table(conn, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _table_cols(conn, name: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({name})").fetchall()}


def install_started_ts(conn) -> int | None:
    """Earliest recorded observation timestamp in this SQLite database."""
    exact = []
    for tbl, col in (("sessions", "started"), ("charger_sessions", "started"), ("battery_samples", "ts")):
        if _has_table(conn, tbl):
            val = conn.execute(f"SELECT MIN({col}) FROM {tbl}").fetchone()[0]
            if val is not None:
                exact.append(int(val))
    min_exact = min(exact) if exact else None
    min_hr = None
    if _has_table(conn, "rollup_hourly_battery"):
        val = conn.execute("SELECT MIN(hour) FROM rollup_hourly_battery").fetchone()[0]
        if val is not None:
            min_hr = int(val)
    if min_exact is not None:
        if min_hr is not None and min_hr < min_exact - 3600:
            return min_hr
        return min_exact
    if min_hr is not None:
        return min_hr
    if _has_table(conn, "rollup_daily_battery"):
        day = conn.execute("SELECT MIN(day) FROM rollup_daily_battery").fetchone()[0]
        if day:
            return int(datetime.strptime(day, "%Y-%m-%d").timestamp())
    return None


def sleep_windows_in_range(conn, start_ts: int, end_ts: int) -> list[dict]:
    if not _has_table(conn, "sleep_windows"):
        return []
    rows = conn.execute(
        "SELECT start_ts, end_ts, wall_sec, sleep_sec, soc_start, soc_end,"
        " pct_per_hour, wh_est, dark_wake_count, top_reason"
        " FROM sleep_windows WHERE end_ts >= ? AND start_ts <= ? ORDER BY start_ts DESC",
        (start_ts, end_ts),
    ).fetchall()
    keys = [
        "start_ts", "end_ts", "wall_sec", "sleep_sec", "soc_start", "soc_end",
        "pct_per_hour", "wh_est", "dark_wake_count", "top_reason",
    ]
    return [dict(zip(keys, r)) for r in rows]


def latest_sleep_window(conn):
    if not _has_table(conn, "sleep_windows"):
        return None
    row = conn.execute(
        "SELECT start_ts, end_ts, wall_sec, sleep_sec, soc_start, soc_end,"
        " pct_per_hour, wh_est, dark_wake_count, top_reason"
        " FROM sleep_windows ORDER BY end_ts DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return None
    keys = [
        "start_ts", "end_ts", "wall_sec", "sleep_sec", "soc_start", "soc_end",
        "pct_per_hour", "wh_est", "dark_wake_count", "top_reason",
    ]
    return dict(zip(keys, row))


def display_context_now(conn):
    row = conn.execute("SELECT value FROM state WHERE key='display_context'").fetchone()
    return json.loads(row[0]) if row else None


def _match_recorded_spans(conn, spans: list[dict], start_ts: int, end_ts: int) -> list[dict]:
    if not spans:
        return []
    recorded = []
    if _has_table(conn, "gap_events"):
        recorded = conn.execute(
            "SELECT start_ts, end_ts, duration_sec, kind, sleep_sec, soc_start, soc_end"
            " FROM gap_events WHERE end_ts >= ? AND start_ts <= ? ORDER BY start_ts",
            (start_ts, end_ts),
        ).fetchall()
    out = []
    for sp in spans:
        s0, s1 = sp["start_ts"], sp["end_ts"]
        matched = None
        for r in recorded:
            overlap = min(s1, r[1]) - max(s0, r[0])
            if (abs(r[0] - s0) <= 90 and abs(r[1] - s1) <= 90) or overlap >= 0.6 * sp["duration_sec"]:
                matched = r
                break
        if matched is not None:
            out.append({
                "start_ts": s0,
                "end_ts": s1,
                "duration_sec": sp["duration_sec"],
                "edge": sp["edge"],
                "kind": matched[3],
                "sleep_sec": matched[4],
                "soc_start": matched[5],
                "soc_end": matched[6],
            })
        else:
            out.append({
                "start_ts": s0,
                "end_ts": s1,
                "duration_sec": sp["duration_sec"],
                "edge": sp["edge"],
                "kind": "unclassified_gap",
                "sleep_sec": None,
                "soc_start": None,
                "soc_end": None,
            })
    return out


def classified_gaps(conn, timestamps, start_ts: int, end_ts: int, max_gap: int) -> list[dict]:
    if end_ts <= start_ts:
        return []
    spans = find_unobserved_spans(timestamps, start_ts, end_ts, max_gap=max_gap)
    return _match_recorded_spans(conn, spans, start_ts, end_ts)


def _hourly_classified_gaps(conn, hour_rows: list[tuple[int, int | None]], win_start: int, now_ts: int, inst_ts: int | None) -> list[dict]:
    eff_start = max(win_start, inst_ts) if inst_ts is not None else win_start
    if now_ts <= eff_start:
        return []
    inst_hour = (inst_ts - inst_ts % 3600) if inst_ts is not None else win_start
    floor_hour = max(win_start, inst_hour)
    hrs = []
    for h, obs_s in sorted(hour_rows, key=lambda x: x[0]):
        if h + 3600 <= eff_start or h >= now_ts:
            continue
        avail = min(now_ts, h + 3600) - max(h, eff_start)
        threshold = min(600, max(60, int(avail * 0.5)))
        if obs_s is None or obs_s >= threshold:
            hrs.append(h)
    spans = []
    if not hrs:
        if inst_ts is not None and now_ts - eff_start > 3600:
            spans.append({"start_ts": eff_start, "end_ts": now_ts, "duration_sec": now_ts - eff_start, "edge": True})
        return _match_recorded_spans(conn, spans, eff_start, now_ts)
    if hrs[0] > floor_hour and hrs[0] > eff_start:
        spans.append({"start_ts": eff_start, "end_ts": hrs[0], "duration_sec": hrs[0] - eff_start, "edge": True})
    for h0, h1 in zip(hrs, hrs[1:]):
        if h1 > h0 + 3600:
            spans.append({"start_ts": h0 + 3600, "end_ts": h1, "duration_sec": h1 - (h0 + 3600), "edge": False})
    last_end = hrs[-1] + 3600
    if now_ts > last_end + 90:
        spans.append({"start_ts": last_end, "end_ts": now_ts, "duration_sec": now_ts - last_end, "edge": True})
    return _match_recorded_spans(conn, spans, eff_start, now_ts)


def source_segments_in_range(conn, start_ts: int, end_ts: int) -> list[dict]:
    if not _has_table(conn, "sessions"):
        return []
    last = latest_sample(conn)
    live_end = min(end_ts, last["ts"]) if last else end_ts
    rows = conn.execute(
        "SELECT kind, started, ended FROM sessions"
        " WHERE started < ? AND COALESCE(ended, ?) > ? ORDER BY started, id",
        (end_ts, live_end, start_ts),
    ).fetchall()
    out = []
    label_map = {"battery": "battery", "charging": "charging", "full": "holding"}
    for kind, started, ended in rows:
        lo = max(start_ts, started)
        hi = min(end_ts, ended if ended is not None else live_end)
        if hi > lo:
            out.append({
                "start_ts": lo,
                "end_ts": hi,
                "state": label_map.get(kind, kind),
            })
    return out


def history(conn, rng: str, now_ts: int):
    inst_ts = install_started_ts(conn)
    if rng == "24h":
        win_start = now_ts - 86400
        battery = [
            dict(zip(["ts", "soc_pct", "watts", "assert_awake", "temp_c", "on_ac", "is_charging"], r))
            for r in conn.execute(
                "SELECT ts - ts % 60, AVG(soc_pct), AVG(watts), MAX(assert_awake),"
                " AVG(temp_c), MAX(on_ac), MAX(is_charging)"
                " FROM battery_samples WHERE ts >= ?"
                " GROUP BY ts - ts % 60 ORDER BY 1",
                (win_start,),
            )
        ]
        components = [
            dict(zip(["ts", "cpu_mw", "gpu_mw", "ane_mw", "package_mw", "soc_temp_c", "ssd_temp_c"], r))
            for r in conn.execute(
                "SELECT ts_minute, cpu_mw, gpu_mw, ane_mw, package_mw, soc_temp_c, ssd_temp_c"
                " FROM component_power WHERE ts_minute >= ?"
                " ORDER BY ts_minute",
                (win_start,),
            )
        ]
        bat_temp = {b["ts"]: b["temp_c"] for b in battery}
        comp_by_min = {c["ts"]: c for c in components}
        all_temp_ts = sorted(set(bat_temp.keys()) | set(comp_by_min.keys()))
        temperature = [
            {
                "ts": t_min,
                "soc_temp_c": comp_by_min.get(t_min, {}).get("soc_temp_c"),
                "ssd_temp_c": comp_by_min.get(t_min, {}).get("ssd_temp_c"),
                "temp_c": bat_temp.get(t_min),
            }
            for t_min in all_temp_ts
        ]
        raw_ts = [
            r[0]
            for r in conn.execute(
                "SELECT ts FROM battery_samples WHERE ts >= ? ORDER BY ts", (win_start,)
            ).fetchall()
        ]
        gap_floor = max(win_start, inst_ts) if inst_ts is not None else win_start
        gaps = (
            classified_gaps(conn, [t for t in raw_ts if t >= gap_floor], gap_floor, now_ts, max_gap=90)
            if inst_ts is not None and now_ts > gap_floor
            else []
        )
        return {
            "window_start_ts": win_start,
            "window_end_ts": now_ts,
            "install_started_ts": inst_ts,
            "resolution_sec": 60,
            "battery": battery,
            "components": components,
            "temperature": temperature,
            "gaps": gaps,
            "sleep_windows": sleep_windows_in_range(conn, win_start, now_ts),
            "source_segments": source_segments_in_range(conn, win_start, now_ts),
        }
    days = {"7d": 7, "30d": 30, "90d": 90}[rng]
    win_start = now_ts - days * 86400
    rh_cols = _table_cols(conn, "rollup_hourly_battery")
    max_t_expr = "max_temp_c" if "max_temp_c" in rh_cols else "avg_temp_c"
    rows = conn.execute(
        "SELECT hour, soc_min, soc_max, avg_watts, avg_cpu_mw, avg_gpu_mw,"
        " avg_ane_mw, avg_package_mw, wh_in, wh_out, avg_temp_c, avg_soc_temp_c,"
        f" avg_ssd_temp_c, on_battery_sec, on_ac_sec, {max_t_expr}"
        " FROM rollup_hourly_battery WHERE hour >= ? ORDER BY hour",
        (win_start,),
    ).fetchall()
    battery = [
        dict(
            zip(
                ["ts", "soc_min", "soc_max", "watts", "temp_c", "max_temp_c", "on_battery_sec", "on_ac_sec"],
                (
                    r[0],
                    r[1],
                    r[2],
                    None if (r[13] is not None and r[14] is not None and (r[13] + r[14]) == 0) else r[3],
                    r[10],
                    r[15],
                    r[13],
                    r[14],
                ),
            )
        )
        for r in rows
    ]
    components = [
        dict(
            zip(
                ["ts", "cpu_mw", "gpu_mw", "ane_mw", "package_mw", "soc_temp_c", "ssd_temp_c"],
                (r[0],) + r[4:8] + (r[11], r[12]),
            )
        )
        for r in rows
    ]
    temperature = [
        {"ts": r[0], "temp_c": r[10], "max_temp_c": r[15], "soc_temp_c": r[11], "ssd_temp_c": r[12]}
        for r in rows
    ]
    hour_rows = [
        (r[0], None if (r[13] is None and r[14] is None) else (r[13] or 0) + (r[14] or 0))
        for r in rows
    ]
    cur_hour = now_ts - now_ts % 3600
    if cur_hour >= win_start and (not hour_rows or hour_rows[-1][0] < cur_hour):
        live_row = conn.execute(
            "SELECT MIN(soc_pct), MAX(soc_pct), AVG(watts), AVG(temp_c), MAX(temp_c), COUNT(*)"
            " FROM battery_samples WHERE ts >= ? AND ts <= ?",
            (cur_hour, now_ts),
        ).fetchone()
        if live_row and live_row[5] > 0:
            battery.append({
                "ts": cur_hour,
                "soc_min": live_row[0],
                "soc_max": live_row[1],
                "watts": live_row[2],
                "temp_c": live_row[3],
                "max_temp_c": live_row[4],
                "on_battery_sec": None,
                "on_ac_sec": None,
            })
            temperature.append({
                "ts": cur_hour,
                "temp_c": live_row[3],
                "max_temp_c": live_row[4],
                "soc_temp_c": None,
                "ssd_temp_c": None,
            })
            hour_rows.append((cur_hour, None))
    return {
        "window_start_ts": win_start,
        "window_end_ts": now_ts,
        "install_started_ts": inst_ts,
        "resolution_sec": 3600,
        "battery": battery,
        "components": components,
        "temperature": temperature,
        "gaps": _hourly_classified_gaps(conn, hour_rows, win_start, now_ts, inst_ts),
        "sleep_windows": sleep_windows_in_range(conn, win_start, now_ts),
        "source_segments": source_segments_in_range(conn, win_start, now_ts),
    }


# Ranges served from raw app_energy (kept 48h) vs hourly rollups (90d).
APP_RAW_WINDOWS = {"1h": 3600, "8h": 8 * 3600, "24h": 86400}


def apps(conn, rng: str, now_ts: int, include_system: bool = False):
    exclude = "" if include_system else f" AND app NOT IN ({_SYS_PH})"
    params = () if include_system else SYSTEM_APPS
    if rng in APP_RAW_WINDOWS:
        rows = conn.execute(
            "SELECT app, SUM(attributed_mwh) FROM app_energy"
            f" WHERE ts_minute >= ?{exclude} GROUP BY app ORDER BY 2 DESC",
            (now_ts - APP_RAW_WINDOWS[rng],) + params).fetchall()
    else:
        days = 7 if rng == "7d" else 30
        rows = conn.execute(
            "SELECT app, SUM(attributed_mwh) FROM rollup_hourly_apps"
            f" WHERE hour >= ?{exclude} GROUP BY app ORDER BY 2 DESC",
            (now_ts - days * 86400,) + params).fetchall()
    total = sum((m for _, m in rows)) if rows else 1.0
    if total == 0:
        total = 1.0
    return [{"app": a, "attributed_wh": m / 1000.0,
             "share_pct": m / total * 100.0} for a, m in rows]


def _day_key_local(ts: int) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def energy(conn, rng: str, now_ts: int):
    """Energy in/out buckets: hourly for 24h/7d, daily for 30d. The
    current bucket is integrated live from raw samples (rollups lag up
    to an hour) and flagged partial."""
    hour = now_ts - now_ts % 3600
    keys = ["ts", "wh_in", "wh_out", "on_battery_sec", "on_ac_sec",
            "avg_brightness"]
    wh_in, wh_out, bat, ac = integrate(conn, hour, now_ts)
    br = conn.execute(
        "SELECT AVG(brightness_pct) FROM battery_samples WHERE ts >= ?",
        (hour,)).fetchone()[0]
    partial = dict(zip(keys, (hour, wh_in, wh_out, bat, ac, br)))
    partial["partial"] = True
    if rng in ("24h", "7d"):
        since = now_ts - (86400 if rng == "24h" else 7 * 86400)
        out = [dict(zip(keys, r)) for r in conn.execute(
            "SELECT hour, wh_in, wh_out, on_battery_sec, on_ac_sec,"
            " avg_brightness FROM rollup_hourly_battery"
            " WHERE hour >= ? AND hour < ? ORDER BY hour", (since, hour))]
        if bat or ac:
            out.append(partial)
        return out
    today = _day_key_local(now_ts)
    out = [dict(zip(["day"] + keys[1:], r)) for r in conn.execute(
        "SELECT day, wh_in, wh_out, on_battery_sec, on_ac_sec,"
        " avg_brightness FROM rollup_daily_battery WHERE day >= ?"
        " AND day < ? ORDER BY day",
        (_day_key_local(now_ts - 30 * 86400), today))]
    midnight = int(datetime.fromtimestamp(now_ts).replace(
        hour=0, minute=0, second=0, microsecond=0).timestamp())
    trow = conn.execute(
        "SELECT SUM(wh_in), SUM(wh_out), SUM(on_battery_sec),"
        " SUM(on_ac_sec), AVG(avg_brightness) FROM rollup_hourly_battery"
        " WHERE hour >= ? AND hour < ?",
        (midnight, hour)).fetchone()
    tvals = [v or 0 for v in trow[:4]]
    if any(tvals) or bat or ac:
        out.append({"day": today,
                    "wh_in": tvals[0] + wh_in, "wh_out": tvals[1] + wh_out,
                    "on_battery_sec": tvals[2] + bat,
                    "on_ac_sec": tvals[3] + ac,
                    "avg_brightness": trow[4] if trow[4] is not None else br,
                    "partial": True})
    for row in out:
        row["ts"] = row.pop("day") if "day" in row else row["ts"]
    return out


# Minimum recent readings before a sensor that never reported counts as
# unsupported rather than briefly missing: ~5 min of 15 s samples, 5 bursts.
SENSOR_MIN_ROWS = {"battery_samples": 20, "component_power": 5}
SENSORS = (("battery_temp", "battery_samples", "ts", "temp_c"),
           ("chip_temp", "component_power", "ts_minute", "soc_temp_c"),
           ("ssd_temp", "component_power", "ts_minute", "ssd_temp_c"))


def sensor_support(conn, now_ts: int, window: int = 3600):
    """'ok' | 'missing' (too few readings to judge) | 'unsupported' (the OS
    reported nothing across a full recent window)."""
    import platform
    out = {"os_version": platform.mac_ver()[0] or None}
    for name, table, ts_col, col in SENSORS:
        rows, values = conn.execute(
            f"SELECT COUNT(*), COUNT({col}) FROM {table} WHERE {ts_col} >= ?",
            (now_ts - window,)).fetchone()
        out[name] = ("ok" if values else
                     "unsupported" if rows >= SENSOR_MIN_ROWS[table] else "missing")
    # Cells and the lifetime record are current-state values in health_now.
    h = health_now(conn) or {}
    fresh = h.get("ts") is not None and now_ts - h["ts"] <= 300
    for name, present in (("cells", bool(h.get("cell_voltage_mv"))),
                          ("lifetime", h.get("operating_time_hours") is not None)):
        out[name] = "ok" if present else "unsupported" if fresh else "missing"
    return out


def status(conn, now_ts: int):
    hb = conn.execute(
        "SELECT value FROM state WHERE key='heartbeat'").fetchone()
    last_sample = conn.execute(
        "SELECT MAX(ts) FROM battery_samples").fetchone()[0]
    last_pm = conn.execute(
        "SELECT MAX(ts_minute) FROM component_power").fetchone()[0]
    rolled = conn.execute(
        "SELECT value FROM state WHERE key='rollup_hourly_done'").fetchone()
    sv_row = conn.execute("SELECT v FROM schema_version").fetchone() if _has_table(conn, "schema_version") else None
    schema_v = int(sv_row[0]) if sv_row and sv_row[0] is not None else None
    sens = sensor_support(conn, now_ts)
    inst_ts = install_started_ts(conn)
    hb_ts = int(hb[0]) if hb else None
    hb_age = (now_ts - hb_ts) if hb_ts is not None else None
    chg_last_raw = get_state_val(conn, "charger_last")
    model_id = "unknown"
    if chg_last_raw:
        try:
            model_id = (json.loads(chg_last_raw).get("model") or {}).get("identifier") or "unknown"
        except (ValueError, TypeError, AttributeError):
            model_id = "unknown"
    sens_txt = ", ".join(f"{k}={v}" for k, v in sens.items() if k != "os_version")
    support_lines = [
        f"batmon compatibility summary (redacted)",
        f"macOS: {sens.get('os_version') or 'unknown'} | Model: {model_id} | Schema: v{schema_v or '?'}",
        f"Collector heartbeat age: {f'{hb_age}s' if hb_age is not None else 'none'} | Sensors: {sens_txt}",
    ]
    return {"heartbeat": hb_ts,
            "last_sample_ts": last_sample,
            "last_powermetrics_ts": last_pm,
            "rollup_hourly_done": int(rolled[0]) if rolled else None,
            "install_started_ts": inst_ts,
            "schema_version": schema_v,
            "support_summary": "\n".join(support_lines),
            "forecast": forecast(conn),
            "sensors": sens,
            "now_ts": now_ts}


def health(conn):
    cols = _table_cols(conn, "battery_health_daily")
    bid_col = "COALESCE(battery_id, 'legacy')" if "battery_id" in cols else "'legacy'"
    os_col = "os_build" if "os_build" in cols else "NULL"
    dc_col = "design_cycle_count" if "design_cycle_count" in cols else "NULL"
    mc_col = "macos_capacity_pct" if "macos_capacity_pct" in cols else "NULL"
    mcond_col = "macos_condition" if "macos_condition" in cols else "NULL"
    keys = [
        "day", "cycle_count", "max_capacity_pct", "design_capacity_mah",
        "battery_id", "os_build", "design_cycle_count",
        "macos_capacity_pct", "macos_condition",
    ]
    return [
        dict(zip(keys, r))
        for r in conn.execute(
            f"SELECT day, cycle_count, max_capacity_pct, design_capacity_mah,"
            f" {bid_col}, {os_col}, {dc_col}, {mc_col}, {mcond_col}"
            " FROM battery_health_daily ORDER BY day"
        )
    ]


def charging(conn, now_ts=None):
    import time
    now_ts = int(time.time()) if now_ts is None else now_ts
    since = now_ts - 30 * 86400
    sessions = [dict(zip(["id", "kind", "started", "ended", "soc_start",
                          "soc_end", "wh"], r))
                for r in conn.execute(
                    "SELECT id, kind, started, ended, soc_start, soc_end, wh"
                    " FROM sessions WHERE started < ? AND COALESCE(ended, ?) > ?"
                    " ORDER BY started DESC LIMIT 200", (now_ts, now_ts, since))]
    # Durations are clipped to the same 30-day window, unlike the old lifetime
    # aggregate. Open segments stop at the last recorded sample.
    last = latest_sample(conn)
    live_end = min(now_ts, last["ts"]) if last else now_ts
    bat = ac = charge_wh = charge_sec = 0
    depth_hist = {}
    for kind, started, ended, ss, se, wh in conn.execute(
            "SELECT kind, started, ended, soc_start, soc_end, wh FROM sessions"
            " WHERE started < ? AND COALESCE(ended, ?) > ?", (now_ts, live_end, since)):
        duration = max(0, min(ended if ended is not None else live_end, now_ts) - max(started, since))
        if kind == "battery":
            bat += duration
            if se is not None and ss - se > 0 and started >= since and ended <= now_ts:
                drop = min(99.999, ss - se)
                lo = int(drop // 10) * 10
                bucket = f"{lo}-{lo + 10}"
                depth_hist[bucket] = depth_hist.get(bucket, 0) + 1
        else:
            ac += duration
        if kind == "charging" and ended and started >= since and ended <= now_ts and wh is not None and duration > 0:
            charge_wh += wh
            charge_sec += duration
    return {"window_days": 30, "sessions": sessions,
            "aggregates": {"battery_sec": bat, "ac_sec": ac,
                           "avg_charge_watts": charge_wh / (charge_sec / 3600) if charge_sec else None,
                           "discharge_depth_hist": depth_hist}}


def anomalies_since(conn, since_id: int):
    results = []
    for r in conn.execute(
        "SELECT id, ts, day, app, wh_today, wh_baseline, ratio, detail"
        " FROM anomalies WHERE id > ? ORDER BY id", (since_id,)
    ):
        d = dict(zip(["id", "ts", "day", "app", "wh_today", "wh_baseline", "ratio", "detail"], r))
        if d["detail"] is not None:
            try:
                d["detail"] = json.loads(d["detail"])
            except json.JSONDecodeError:
                d["detail"] = None
        results.append(d)
    return results


def low_charge_episodes(conn, start, end):
    """Re-arm at 20%; sleep fragments below 10% remain one observed episode."""
    armed = True
    count = 0
    latest = latest_sample(conn)
    for started, ended, soc_start, soc_end, kind in conn.execute(
            'SELECT started, ended, soc_start, soc_end, kind FROM sessions '
            'WHERE started < ? ORDER BY started, id', (end,)):
        if ended is None and latest and latest['ts'] >= started:
            ended, soc_end = latest['ts'], latest['soc_pct']
        for ts, soc in ((started, soc_start), (ended, soc_end)):
            if ts is None or soc is None or ts >= end:
                continue
            if soc >= 20:
                armed = True
            elif soc < 10 and armed:
                if start <= ts and kind == 'battery':
                    count += 1
                armed = False
    return count


OVERNIGHT_MIN_SEC = 2 * 3600  # ignore short evening top-ups


def charging_habits(conn, now_ts: int) -> dict:
    """30-day observed habits. 'full' means AC not charging, not 100% SoC.

    High-charge exposure is an endpoint-based estimate over noncharging AC
    segments with both endpoints >=95%; it cannot resolve within-segment dips.
    """
    since = now_ts - 30 * 86400
    last = latest_sample(conn)
    live_end = min(now_ts, last["ts"]) if last else now_ts
    full_sec = session_ac_sec = 0
    overnight = 0
    for kind, started, ended, ss, se in conn.execute(
            "SELECT kind, started, ended, soc_start, soc_end FROM sessions"
            " WHERE kind != 'battery' AND started < ? AND COALESCE(ended, ?) > ?",
            (now_ts, live_end, since)):
        stop = min(ended if ended is not None else live_end, now_ts)
        duration = max(0, stop - max(started, since))
        session_ac_sec += duration
        endpoint = se if ended is not None else (last["soc_pct"] if last else None)
        if kind == 'full' and endpoint is not None and min(ss, endpoint) >= 95:
            full_sec += duration
        hour = datetime.fromtimestamp(started).hour
        if started >= since and duration >= OVERNIGHT_MIN_SEC and (hour >= 22 or hour < 6):
            overnight += 1
    ac_sec, bat_sec = conn.execute(
        "SELECT COALESCE(SUM(on_ac_sec), 0), COALESCE(SUM(on_battery_sec), 0)"
        " FROM rollup_hourly_battery WHERE hour >= ? AND hour < ?", (since, now_ts)).fetchone()
    since_day = _day_key_local(since)
    today = _day_key_local(now_ts)
    cyc = conn.execute(
        "SELECT MIN(cycle_count), MAX(cycle_count), COUNT(cycle_count)"
        " FROM battery_health_daily WHERE day >= ? AND day <= ?"
        " AND cycle_count IS NOT NULL", (since_day, today)).fetchone()
    cycles_30d = cyc[1] - cyc[0] if cyc and cyc[2] >= 2 else None
    temp = conn.execute(
        "SELECT SUM(avg_temp_c * (COALESCE(on_ac_sec,0)+COALESCE(on_battery_sec,0))),"
        " SUM(COALESCE(on_ac_sec,0)+COALESCE(on_battery_sec,0))"
        " FROM rollup_hourly_battery WHERE hour >= ? AND hour < ? AND avg_temp_c IS NOT NULL",
        (since, now_ts)).fetchone()
    total = ac_sec + bat_sec
    has_battery_segments = conn.execute(
        "SELECT 1 FROM sessions WHERE kind='battery' AND started < ?"
        " AND COALESCE(ended, ?) > ? AND COALESCE(ended, ?) > started LIMIT 1",
        (now_ts, live_end, since, live_end)).fetchone() is not None
    rh_cols = _table_cols(conn, "rollup_hourly_battery")
    warm_h = hot_h = v2_ge95_h = bat_lt20_h = clamshell_ac_h = None
    if "high_soc_warm_sec" in rh_cols:
        exp_row = conn.execute(
            "SELECT SUM(high_soc_warm_sec), SUM(hot_charge_sec), SUM(ac_soc_ge95_sec),"
            " SUM(bat_soc_lt20_sec), SUM(clamshell_ac_sec)"
            " FROM rollup_hourly_battery WHERE hour >= ? AND hour < ? AND COALESCE(rollup_version, 1) >= 2",
            (since, now_ts),
        ).fetchone()
        if exp_row and any(v is not None for v in exp_row):
            warm_h = (exp_row[0] or 0.0) / 3600.0
            hot_h = (exp_row[1] or 0.0) / 3600.0
            v2_ge95_h = (exp_row[2] or 0.0) / 3600.0
            bat_lt20_h = (exp_row[3] or 0.0) / 3600.0
            clamshell_ac_h = (exp_row[4] or 0.0) / 3600.0

    manual_desk_cycles = 0
    for s_start, s_end in conn.execute(
        "SELECT soc_start, soc_end FROM sessions"
        " WHERE kind='battery' AND started >= ? AND ended IS NOT NULL",
        (now_ts - 14 * 86400,),
    ):
        if s_start is not None and s_end is not None and s_start >= 92 and s_end <= 35:
            manual_desk_cycles += 1

    return {
        "window_days": 30,
        "full_pct_of_ac": full_sec / session_ac_sec * 100 if session_ac_sec else None,
        "high_charge_h": v2_ge95_h if v2_ge95_h is not None else full_sec / 3600,
        "high_charge_basis": "v2_linear_ac_ge_95" if v2_ge95_h is not None else "noncharging_ac_segment_endpoints_ge_95",
        "high_soc_warm_h": warm_h,
        "hot_charge_h": hot_h,
        "bat_lt20_h": bat_lt20_h,
        "clamshell_ac_h": clamshell_ac_h,
        "manual_desk_cycles_14d": manual_desk_cycles,
        "ac_share_pct": ac_sec / total * 100 if total else None,
        "deep_discharges": low_charge_episodes(conn, since, now_ts) if has_battery_segments else None,
        "overnight_sessions": overnight,
        "cycles_30d": cycles_30d,
        "avg_temp_c": temp[0] / temp[1] if temp[1] else None,
        "temperature_observed_h": (temp[1] or 0) / 3600,
        "observed_h": total / 3600,
    }


def avg_brightness_7d(conn, now_ts: int):
    return conn.execute(
        "SELECT AVG(avg_brightness) FROM rollup_hourly_battery"
        " WHERE hour >= ?", (now_ts - 7 * 86400,)).fetchone()[0]

MIN_PREDICTION_POINTS = 30
MIN_PREDICTION_SPAN_DAYS = 60
MIN_PREDICTION_WEEKS = 8
MIN_PREDICTION_R2 = 0.25
MAX_PREDICTION_SLOPE_PCT_PER_DAY = 0.05


def _prediction_coverage(rows):
    points = len(rows)
    first_day = rows[0][0] if rows else None
    last_day = rows[-1][0] if rows else None
    if rows:
        first = datetime.strptime(first_day, "%Y-%m-%d")
        last = datetime.strptime(last_day, "%Y-%m-%d")
        span_days = (last - first).days
    else:
        last = None
        span_days = 0
    remaining_points = max(0, MIN_PREDICTION_POINTS - points)
    remaining_span_days = max(0, MIN_PREDICTION_SPAN_DAYS - span_days)
    remaining_days = max(remaining_points, remaining_span_days)
    return {
        "days": points,
        "points": points,
        "span_days": span_days,
        "first_day": first_day,
        "last_day": last_day,
        "required_points": MIN_PREDICTION_POINTS,
        "required_span_days": MIN_PREDICTION_SPAN_DAYS,
        "required_weeks": MIN_PREDICTION_WEEKS,
        "remaining_points": remaining_points,
        "remaining_span_days": remaining_span_days,
        "estimated_ready_day": (
            (last + timedelta(days=remaining_days)).strftime("%Y-%m-%d")
            if last is not None and remaining_days else last_day
        ),
    }


def health_prediction(conn):
    """Robust linear trend over weekly median capacity observations within the active battery series."""
    cols = _table_cols(conn, "battery_health_daily")
    if "battery_id" in cols:
        latest_bid_row = conn.execute(
            "SELECT COALESCE(battery_id, 'legacy') FROM battery_health_daily ORDER BY day DESC LIMIT 1"
        ).fetchone()
        active_bid = latest_bid_row[0] if latest_bid_row else "legacy"
        rows = conn.execute(
            "SELECT day, max_capacity_pct FROM battery_health_daily"
            " WHERE max_capacity_pct IS NOT NULL AND COALESCE(battery_id, 'legacy') = ? ORDER BY day",
            (active_bid,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT day, max_capacity_pct FROM battery_health_daily"
            " WHERE max_capacity_pct IS NOT NULL ORDER BY day"
        ).fetchall()
    coverage = _prediction_coverage(rows)
    if not rows:
        return {"status": "insufficient_data", **coverage, "weeks": 0}

    d0 = datetime.strptime(rows[0][0], "%Y-%m-%d")
    xs = [(datetime.strptime(d, "%Y-%m-%d") - d0).days for d, _ in rows]
    ys = [c for _, c in rows]
    buckets = {}
    for x, y in zip(xs, ys):
        buckets.setdefault(x // 7, []).append((x, y))
    weekly = [(median(x for x, _ in values),
               median(y for _, y in values))
              for _, values in sorted(buckets.items())]
    coverage["weeks"] = len(weekly)
    coverage["remaining_weeks"] = max(
        0, MIN_PREDICTION_WEEKS - len(weekly))
    remaining_days = max(
        coverage["remaining_points"],
        coverage["remaining_span_days"],
        coverage["remaining_weeks"] * 7,
    )
    if coverage["last_day"] and remaining_days:
        last = datetime.strptime(coverage["last_day"], "%Y-%m-%d")
        coverage["estimated_ready_day"] = (
            last + timedelta(days=remaining_days)).strftime("%Y-%m-%d")
    if (len(rows) < MIN_PREDICTION_POINTS
            or coverage["span_days"] < MIN_PREDICTION_SPAN_DAYS
            or len(weekly) < MIN_PREDICTION_WEEKS):
        return {"status": "insufficient_data", **coverage}

    pair_slopes = [
        (y2 - y1) / (x2 - x1)
        for i, (x1, y1) in enumerate(weekly)
        for x2, y2 in weekly[i + 1:]
        if x2 != x1
    ]
    slope = median(pair_slopes) if pair_slopes else 0.0
    intercept = median(y - slope * x for x, y in weekly)
    residuals = [y - (intercept + slope * x) for x, y in weekly]
    mean_y = sum(y for _, y in weekly) / len(weekly)
    ss_res = sum(r * r for r in residuals)
    ss_tot = sum((y - mean_y) ** 2 for _, y in weekly)
    trend_r2 = 1.0 if ss_tot == 0 and ss_res == 0 else (
        1.0 - ss_res / ss_tot if ss_tot else 0.0)
    current_pct = median(ys[-7:])

    base = {
        **coverage,
        "current_pct": current_pct,
        "slope_pct_per_day": slope,
        "trend_r2": trend_r2,
        "method": "weekly_median_theil_sen",
    }
    if (abs(slope) > MAX_PREDICTION_SLOPE_PCT_PER_DAY
            or trend_r2 < MIN_PREDICTION_R2):
        return {"status": "unstable_trend", **base}

    def _proj(days_ahead):
        return max(0.0, min(100.0, current_pct + slope * days_ahead))

    return {"status": "ok", **base,
            "pct_in_1y": _proj(365), "pct_in_2y": _proj(730)}
