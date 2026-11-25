"""Hourly/daily rollups, retention prune, daily health snapshot.
hour = UTC epoch floored to 3600. day = local calendar day (tz param is
for tests; None = system local). Hours are bucketed into days by
day_key(hour_start): DST days get 23 or 25 hourly rows, correctly."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from batmond import cell_diagnostics
from batmond.db import get_state, set_state
from batmond.intervals import MAX_GAP_SEC, integrate_samples
from batmond.model_specs import compute_battery_id

RAW_KEEP_SEC = 48 * 3600
HOURLY_KEEP_SEC = 90 * 86400
VACUUM_EVERY_SEC = 30 * 86400
ROLLUP_VERSION = 2


def day_key(ts: int, tz=None) -> str:
    return datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d")


def _sample_select_sql(conn) -> str:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(battery_samples)").fetchall()}
    clam = "clamshell" if "clamshell" in cols else "NULL"
    ext = "ext_display" if "ext_display" in cols else "NULL"
    return (
        "SELECT ts, on_ac, is_charging, watts, brightness_pct, soc_pct, temp_c, "
        f"{clam}, {ext} FROM battery_samples WHERE ts >= ? AND ts <= ? ORDER BY ts"
    )


def backfill_recent_v2_rollups(conn, now_ts: int) -> int:
    """Re-roll completed hours within retained raw history that still have rollup_version < 2."""
    current_hour = now_ts - now_ts % 3600
    first_raw = conn.execute("SELECT MIN(ts) FROM battery_samples").fetchone()[0]
    if first_raw is None:
        return 0
    start_hour = max(first_raw - first_raw % 3600, current_hour - RAW_KEEP_SEC)
    stale_hours = [
        r[0]
        for r in conn.execute(
            "SELECT hour FROM rollup_hourly_battery "
            "WHERE hour >= ? AND hour < ? AND COALESCE(rollup_version, 1) < 2 "
            "ORDER BY hour",
            (start_hour, current_hour),
        ).fetchall()
    ]
    for hour in stale_hours:
        _roll_one_hour(conn, hour)
    if stale_hours:
        conn.commit()
    return len(stale_hours)


def rollup_hourly(conn, now_ts: int) -> None:
    current_hour = now_ts - now_ts % 3600
    done = get_state(conn, "rollup_hourly_done")
    if done is None:
        first = conn.execute(
            "SELECT MIN(ts) FROM battery_samples").fetchone()[0]
        if first is None:
            return
        done = first - first % 3600 - 3600
    done = int(done)
    for hour in range(done + 3600, current_hour, 3600):
        _roll_one_hour(conn, hour)
    if get_state(conn, "rollup_v2_backfilled") != "1":
        backfill_recent_v2_rollups(conn, now_ts)
        set_state(conn, "rollup_v2_backfilled", "1")
    set_state(conn, "rollup_hourly_done", str(current_hour - 3600))
    conn.commit()


def _roll_one_hour(conn, hour: int) -> None:
    cell_diagnostics.roll_hour(conn, hour)
    end = hour + 3600
    agg = conn.execute(
        "SELECT MIN(soc_pct), MAX(soc_pct), AVG(watts), AVG(brightness_pct), AVG(temp_c), MAX(temp_c)"
        " FROM battery_samples WHERE ts >= ? AND ts < ?", (hour, end)
    ).fetchone()
    sample_rows = conn.execute(
        _sample_select_sql(conn), (hour - MAX_GAP_SEC, end + MAX_GAP_SEC)
    ).fetchall()
    stats = integrate_samples(sample_rows, hour, end, max_gap=MAX_GAP_SEC)
    if agg[0] is None and stats["observed_sec"] <= 0:
        has_apps = conn.execute(
            "SELECT 1 FROM app_energy WHERE ts_minute >= ? AND ts_minute < ?"
            " LIMIT 1", (hour, end)).fetchone()
        if not has_apps:
            return  # daemon was asleep/off this hour: honest hole

    comp = conn.execute(
        "SELECT AVG(cpu_mw), AVG(gpu_mw), AVG(ane_mw), AVG(package_mw), AVG(soc_temp_c), AVG(ssd_temp_c)"
        " FROM component_power WHERE ts_minute >= ? AND ts_minute < ?",
        (hour, end)).fetchone()

    has_power = stats["power_observed_sec"] > 0
    wh_in = stats["wh_in"] if has_power else (0.0 if agg[2] is not None else None)
    wh_out = stats["wh_out"] if has_power else (0.0 if agg[2] is not None else None)
    avg_watts = stats["avg_watts"] if has_power else agg[2]
    avg_bright = stats["avg_brightness"] if stats["brightness_observed_sec"] > 0 else agg[3]
    avg_temp = stats["avg_temp_c"] if stats["temp_observed_sec"] > 0 else agg[4]
    max_temp = stats["max_temp_c"] if stats["max_temp_c"] is not None else agg[5]

    conn.execute(
        "INSERT OR REPLACE INTO rollup_hourly_battery("
        "hour, soc_min, soc_max, wh_in, wh_out, avg_watts, on_battery_sec, on_ac_sec,"
        " avg_brightness, avg_cpu_mw, avg_gpu_mw, avg_ane_mw, avg_package_mw,"
        " avg_temp_c, avg_soc_temp_c, avg_ssd_temp_c, rollup_version,"
        " power_observed_sec, temp_observed_sec, brightness_observed_sec, max_temp_c,"
        " ac_soc_lt80_sec, ac_soc_80_95_sec, ac_soc_ge95_sec,"
        " bat_soc_lt20_sec, bat_soc_lt10_sec, high_soc_warm_sec, hot_charge_sec,"
        " clamshell_ac_sec, ext_display_sec"
        ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            hour,
            agg[0],
            agg[1],
            wh_in,
            wh_out,
            avg_watts,
            int(round(stats["on_battery_sec"])),
            int(round(stats["on_ac_sec"])),
            avg_bright,
            comp[0],
            comp[1],
            comp[2],
            comp[3],
            avg_temp,
            comp[4],
            comp[5],
            ROLLUP_VERSION,
            stats["power_observed_sec"],
            stats["temp_observed_sec"],
            stats["brightness_observed_sec"],
            max_temp,
            stats["ac_soc_lt80_sec"],
            stats["ac_soc_80_95_sec"],
            stats["ac_soc_ge95_sec"],
            stats["bat_soc_lt20_sec"],
            stats["bat_soc_lt10_sec"],
            stats["high_soc_warm_sec"],
            stats["hot_charge_sec"],
            stats["clamshell_ac_sec"],
            stats["ext_display_sec"],
        ),
    )
    conn.execute(
        "INSERT OR REPLACE INTO rollup_hourly_apps(hour, app,"
        " attributed_mwh, avg_energy_impact)"
        " SELECT ?, app, SUM(attributed_mwh), AVG(energy_impact)"
        " FROM app_energy WHERE ts_minute >= ? AND ts_minute < ?"
        " GROUP BY app", (hour, hour, end))


def _weighted_expr(val_col: str, dur_col: str) -> str:
    weight = (
        f"COALESCE({dur_col}, "
        "CASE WHEN (COALESCE(on_battery_sec,0)+COALESCE(on_ac_sec,0)) > 0 "
        "THEN (COALESCE(on_battery_sec,0)+COALESCE(on_ac_sec,0)) ELSE 1.0 END)"
    )
    return (
        f"SUM(CASE WHEN {val_col} IS NOT NULL THEN {val_col} * ({weight}) END) / "
        f"NULLIF(SUM(CASE WHEN {val_col} IS NOT NULL THEN ({weight}) END), 0)"
    )


def _hour_weight_expr(val_col: str) -> str:
    weight = (
        "CASE WHEN (COALESCE(on_battery_sec,0)+COALESCE(on_ac_sec,0)) > 0 "
        "THEN (COALESCE(on_battery_sec,0)+COALESCE(on_ac_sec,0)) ELSE 1.0 END"
    )
    return (
        f"SUM(CASE WHEN {val_col} IS NOT NULL THEN {val_col} * ({weight}) END) / "
        f"NULLIF(SUM(CASE WHEN {val_col} IS NOT NULL THEN ({weight}) END), 0)"
    )


def rollup_daily(conn, now_ts: int, tz=None) -> None:
    today = day_key(now_ts, tz)
    cutoff = now_ts - 89 * 86400
    hours = conn.execute(
        "SELECT hour FROM rollup_hourly_battery WHERE hour >= ? ORDER BY hour",
        (cutoff,)
    ).fetchall()
    days: dict[str, list[int]] = {}
    for (hour,) in hours:
        d = day_key(hour, tz)
        if d < today:
            days.setdefault(d, []).append(hour)
    for d, hlist in days.items():
        cell_diagnostics.roll_day(conn, d, hlist)
        ph = ",".join("?" * len(hlist))
        cand_sec = conn.execute(
            f"SELECT COALESCE(SUM(COALESCE(on_battery_sec,0)+COALESCE(on_ac_sec,0)), 0) "
            f"FROM rollup_hourly_battery WHERE hour IN ({ph})",
            hlist,
        ).fetchone()[0]
        existing = conn.execute(
            "SELECT COALESCE(on_battery_sec,0)+COALESCE(on_ac_sec,0) "
            "FROM rollup_daily_battery WHERE day=?",
            (d,),
        ).fetchone()
        # Retention guard: near the 90-day hourly cutoff, partial remaining hours
        # must never overwrite an existing fuller daily summary.
        if existing is not None and existing[0] > cand_sec:
            continue

        conn.execute(
            f"INSERT OR REPLACE INTO rollup_daily_battery("
            f"day, soc_min, soc_max, wh_in, wh_out, avg_watts, on_battery_sec, on_ac_sec,"
            f" avg_brightness, avg_cpu_mw, avg_gpu_mw, avg_ane_mw, avg_package_mw,"
            f" avg_temp_c, avg_soc_temp_c, avg_ssd_temp_c, rollup_version,"
            f" power_observed_sec, temp_observed_sec, brightness_observed_sec, max_temp_c,"
            f" ac_soc_lt80_sec, ac_soc_80_95_sec, ac_soc_ge95_sec,"
            f" bat_soc_lt20_sec, bat_soc_lt10_sec, high_soc_warm_sec, hot_charge_sec,"
            f" clamshell_ac_sec, ext_display_sec"
            f") SELECT ?, MIN(soc_min), MAX(soc_max), SUM(wh_in), SUM(wh_out),"
            f" {_weighted_expr('avg_watts', 'power_observed_sec')},"
            f" SUM(on_battery_sec), SUM(on_ac_sec),"
            f" {_weighted_expr('avg_brightness', 'brightness_observed_sec')},"
            f" {_hour_weight_expr('avg_cpu_mw')},"
            f" {_hour_weight_expr('avg_gpu_mw')},"
            f" {_hour_weight_expr('avg_ane_mw')},"
            f" {_hour_weight_expr('avg_package_mw')},"
            f" {_weighted_expr('avg_temp_c', 'temp_observed_sec')},"
            f" {_hour_weight_expr('avg_soc_temp_c')},"
            f" {_hour_weight_expr('avg_ssd_temp_c')},"
            f" MIN(COALESCE(rollup_version, 1)),"
            f" SUM(power_observed_sec), SUM(temp_observed_sec), SUM(brightness_observed_sec),"
            f" MAX(max_temp_c),"
            f" SUM(ac_soc_lt80_sec), SUM(ac_soc_80_95_sec), SUM(ac_soc_ge95_sec),"
            f" SUM(bat_soc_lt20_sec), SUM(bat_soc_lt10_sec),"
            f" SUM(high_soc_warm_sec), SUM(hot_charge_sec),"
            f" SUM(clamshell_ac_sec), SUM(ext_display_sec)"
            f" FROM rollup_hourly_battery WHERE hour IN ({ph})",
            [d] + hlist,
        )
        conn.execute("DELETE FROM rollup_daily_apps WHERE day=?", (d,))
        conn.execute(
            f"INSERT OR REPLACE INTO rollup_daily_apps"
            f" SELECT ?, app, SUM(attributed_mwh) FROM rollup_hourly_apps"
            f" WHERE hour IN ({ph}) GROUP BY app", [d] + hlist)
    conn.commit()


def prune(conn, now_ts: int) -> None:
    from batmond.chargers import prune as prune_chargers
    prune_chargers(conn, now_ts)
    raw_cut = now_ts - RAW_KEEP_SEC
    conn.execute("DELETE FROM battery_diagnostics_samples WHERE ts < ?", (raw_cut,))
    conn.execute("DELETE FROM battery_samples WHERE ts < ?", (raw_cut,))
    conn.execute("DELETE FROM app_energy WHERE ts_minute < ?", (raw_cut,))
    conn.execute("DELETE FROM component_power WHERE ts_minute < ?",
                 (raw_cut,))
    hourly_cut = now_ts - HOURLY_KEEP_SEC
    conn.execute("DELETE FROM battery_diagnostics_hourly WHERE hour < ?", (hourly_cut,))
    conn.execute("DELETE FROM rollup_hourly_battery WHERE hour < ?",
                 (hourly_cut,))
    conn.execute("DELETE FROM rollup_hourly_apps WHERE hour < ?",
                 (hourly_cut,))
    existing_tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if "gap_events" in existing_tables:
        conn.execute("DELETE FROM gap_events WHERE end_ts < ?", (now_ts - 180 * 86400,))
    if "sleep_windows" in existing_tables:
        conn.execute("DELETE FROM sleep_windows WHERE end_ts < ?", (now_ts - 365 * 86400,))
    last_vac = get_state(conn, "last_vacuum")
    if last_vac is None or now_ts - int(last_vac) > VACUUM_EVERY_SEC:
        conn.execute("PRAGMA incremental_vacuum")
        set_state(conn, "last_vacuum", str(now_ts))
    conn.commit()


def snapshot_health(
    conn,
    sample,
    now_ts: int,
    tz=None,
    health_meta: Optional[dict] = None,
) -> None:
    meta = health_meta or {}
    model_id = meta.get("model_id")
    serial_hash = getattr(sample, "battery_serial_hash", None)
    design_cycles = getattr(sample, "design_cycle_count", None)
    battery_id = compute_battery_id(model_id, serial_hash, sample.design_capacity_mah)
    os_build = meta.get("os_build")
    macos_cap = meta.get("macos_capacity_pct")
    macos_cond = meta.get("macos_condition")
    d_key = day_key(now_ts, tz)

    conn.execute(
        "INSERT INTO battery_health_daily("
        "day, cycle_count, max_capacity_pct, design_capacity_mah,"
        " battery_id, os_build, design_cycle_count, macos_capacity_pct, macos_condition"
        ") VALUES (?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(day) DO UPDATE SET "
        "battery_id = CASE WHEN battery_health_daily.battery_id IS NULL OR battery_health_daily.battery_id = 'legacy' "
        "THEN excluded.battery_id ELSE battery_health_daily.battery_id END, "
        "os_build = COALESCE(battery_health_daily.os_build, excluded.os_build), "
        "design_cycle_count = COALESCE(battery_health_daily.design_cycle_count, excluded.design_cycle_count), "
        "macos_capacity_pct = COALESCE(excluded.macos_capacity_pct, battery_health_daily.macos_capacity_pct), "
        "macos_condition = COALESCE(excluded.macos_condition, battery_health_daily.macos_condition)",
        (
            d_key,
            sample.cycle_count,
            sample.max_capacity_pct,
            sample.design_capacity_mah,
            battery_id,
            os_build,
            design_cycles,
            macos_cap,
            macos_cond,
        ),
    )
    conn.commit()
