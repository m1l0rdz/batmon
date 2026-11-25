"""Schema and connection helpers. batmond is the ONLY writer (open_rw);
web/plugin/tests read via open_ro. Design doc section 6 + amendments D1-D4."""
from __future__ import annotations

import os
import sqlite3

from batmond.cell_diagnostics import DDL as DIAGNOSTICS_DDL
from batmond.chargers import DDL as CHARGERS_DDL

SCHEMA_VERSION = 7

DDL = """
CREATE TABLE IF NOT EXISTS schema_version(v INTEGER NOT NULL);

CREATE TABLE IF NOT EXISTS battery_samples(
  ts             INTEGER PRIMARY KEY,
  soc_pct        REAL NOT NULL,
  current_ma     REAL,
  voltage_mv     REAL,
  watts          REAL,
  is_charging    INTEGER NOT NULL,
  on_ac          INTEGER NOT NULL,
  temp_c         REAL,
  brightness_pct REAL,
  assert_awake   INTEGER,
  clamshell      INTEGER,
  ext_display    INTEGER
);

CREATE TABLE IF NOT EXISTS app_energy(
  ts_minute      INTEGER NOT NULL,
  app            TEXT NOT NULL,
  pid_count      INTEGER NOT NULL,
  energy_impact  REAL NOT NULL,
  cpu_ms_per_s   REAL,
  gpu_ms_per_s   REAL,
  attributed_mwh REAL NOT NULL,
  PRIMARY KEY(ts_minute, app)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS component_power(
  ts_minute        INTEGER PRIMARY KEY,
  cpu_mw REAL, gpu_mw REAL, ane_mw REAL, dram_mw REAL,
  package_mw REAL, soc_temp_c REAL, ssd_temp_c REAL,
  thermal_pressure TEXT
);

CREATE TABLE IF NOT EXISTS rollup_hourly_battery(
  hour INTEGER PRIMARY KEY,
  soc_min REAL, soc_max REAL,
  wh_in REAL, wh_out REAL,
  avg_watts REAL,
  on_battery_sec INTEGER, on_ac_sec INTEGER,
  avg_brightness REAL,
  avg_cpu_mw REAL, avg_gpu_mw REAL, avg_ane_mw REAL, avg_package_mw REAL,
  avg_temp_c REAL, avg_soc_temp_c REAL, avg_ssd_temp_c REAL,
  rollup_version INTEGER,
  power_observed_sec REAL,
  temp_observed_sec REAL,
  brightness_observed_sec REAL,
  max_temp_c REAL,
  ac_soc_lt80_sec REAL,
  ac_soc_80_95_sec REAL,
  ac_soc_ge95_sec REAL,
  bat_soc_lt20_sec REAL,
  bat_soc_lt10_sec REAL,
  high_soc_warm_sec REAL,
  hot_charge_sec REAL,
  clamshell_ac_sec REAL,
  ext_display_sec REAL
);

CREATE TABLE IF NOT EXISTS rollup_hourly_apps(
  hour INTEGER NOT NULL,
  app TEXT NOT NULL,
  attributed_mwh REAL NOT NULL,
  avg_energy_impact REAL,
  PRIMARY KEY(hour, app)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS rollup_daily_battery(
  day TEXT PRIMARY KEY,
  soc_min REAL, soc_max REAL,
  wh_in REAL, wh_out REAL,
  avg_watts REAL,
  on_battery_sec INTEGER, on_ac_sec INTEGER,
  avg_brightness REAL,
  avg_cpu_mw REAL, avg_gpu_mw REAL, avg_ane_mw REAL, avg_package_mw REAL,
  avg_temp_c REAL, avg_soc_temp_c REAL, avg_ssd_temp_c REAL,
  rollup_version INTEGER,
  power_observed_sec REAL,
  temp_observed_sec REAL,
  brightness_observed_sec REAL,
  max_temp_c REAL,
  ac_soc_lt80_sec REAL,
  ac_soc_80_95_sec REAL,
  ac_soc_ge95_sec REAL,
  bat_soc_lt20_sec REAL,
  bat_soc_lt10_sec REAL,
  high_soc_warm_sec REAL,
  hot_charge_sec REAL,
  clamshell_ac_sec REAL,
  ext_display_sec REAL
);

CREATE TABLE IF NOT EXISTS rollup_daily_apps(
  day TEXT NOT NULL,
  app TEXT NOT NULL,
  attributed_mwh REAL NOT NULL,
  PRIMARY KEY(day, app)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS sessions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL CHECK(kind IN ('battery','charging','full')),
  started INTEGER NOT NULL,
  ended INTEGER,
  soc_start REAL NOT NULL,
  soc_end REAL,
  wh REAL
);

CREATE TABLE IF NOT EXISTS battery_health_daily(
  day TEXT PRIMARY KEY,
  cycle_count INTEGER,
  max_capacity_pct REAL,
  design_capacity_mah REAL,
  battery_id TEXT,
  os_build TEXT,
  design_cycle_count INTEGER,
  macos_capacity_pct REAL,
  macos_condition TEXT
);

CREATE TABLE IF NOT EXISTS anomalies(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts INTEGER NOT NULL,
  day TEXT NOT NULL,
  app TEXT NOT NULL,
  wh_today REAL NOT NULL,
  wh_baseline REAL NOT NULL,
  ratio REAL NOT NULL,
  detail TEXT,
  UNIQUE(day, app)
);

CREATE TABLE IF NOT EXISTS state(
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dark_wakes(
  ts INTEGER,
  duration_sec INTEGER,
  reason TEXT,
  wh_drained REAL
);

CREATE TABLE IF NOT EXISTS gap_events(
  start_ts INTEGER PRIMARY KEY,
  end_ts INTEGER NOT NULL,
  duration_sec INTEGER NOT NULL,
  kind TEXT NOT NULL,
  sleep_sec INTEGER,
  soc_start REAL,
  soc_end REAL,
  detail_json TEXT
);
CREATE INDEX IF NOT EXISTS gap_events_end ON gap_events(end_ts);

CREATE TABLE IF NOT EXISTS sleep_windows(
  start_ts INTEGER PRIMARY KEY,
  end_ts INTEGER NOT NULL,
  wall_sec INTEGER NOT NULL,
  sleep_sec INTEGER NOT NULL,
  soc_start REAL NOT NULL,
  soc_end REAL NOT NULL,
  pct_per_hour REAL NOT NULL,
  wh_est REAL,
  dark_wake_count INTEGER DEFAULT 0,
  top_reason TEXT
);
CREATE INDEX IF NOT EXISTS sleep_windows_end ON sleep_windows(end_ts);
"""

_ROLLUP_V7_COLUMNS = (
    ("avg_temp_c", "REAL"),
    ("avg_soc_temp_c", "REAL"),
    ("avg_ssd_temp_c", "REAL"),
    ("rollup_version", "INTEGER"),
    ("power_observed_sec", "REAL"),
    ("temp_observed_sec", "REAL"),
    ("brightness_observed_sec", "REAL"),
    ("max_temp_c", "REAL"),
    ("ac_soc_lt80_sec", "REAL"),
    ("ac_soc_80_95_sec", "REAL"),
    ("ac_soc_ge95_sec", "REAL"),
    ("bat_soc_lt20_sec", "REAL"),
    ("bat_soc_lt10_sec", "REAL"),
    ("high_soc_warm_sec", "REAL"),
    ("hot_charge_sec", "REAL"),
    ("clamshell_ac_sec", "REAL"),
    ("ext_display_sec", "REAL"),
)


def _ensure_columns(conn: sqlite3.Connection, table: str, columns: tuple[tuple[str, str], ...]) -> None:
    existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if not existing:
        return
    for col, col_type in columns:
        if col not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_type}")


def open_rw(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
    conn.executescript(DDL + DIAGNOSTICS_DDL + CHARGERS_DDL)
    v_row = conn.execute("SELECT v FROM schema_version").fetchone()
    if v_row is None:
        conn.execute("INSERT INTO schema_version(v) VALUES (?)",
                     (SCHEMA_VERSION,))
        current_v = SCHEMA_VERSION
    else:
        current_v = v_row[0]

    if current_v < 4:
        _ensure_columns(conn, "component_power", (("soc_temp_c", "REAL"), ("ssd_temp_c", "REAL")))
        _ensure_columns(conn, "anomalies", (("detail", "TEXT"),))

    if current_v < 7:
        _ensure_columns(conn, "battery_samples", (("clamshell", "INTEGER"), ("ext_display", "INTEGER")))
        _ensure_columns(conn, "rollup_hourly_battery", _ROLLUP_V7_COLUMNS)
        _ensure_columns(conn, "rollup_daily_battery", _ROLLUP_V7_COLUMNS)
        _ensure_columns(
            conn,
            "battery_health_daily",
            (
                ("battery_id", "TEXT"),
                ("os_build", "TEXT"),
                ("design_cycle_count", "INTEGER"),
                ("macos_capacity_pct", "REAL"),
                ("macos_condition", "TEXT"),
            ),
        )
        bhd_cols = {r[1] for r in conn.execute("PRAGMA table_info(battery_health_daily)").fetchall()}
        if "battery_id" in bhd_cols:
            conn.execute("UPDATE battery_health_daily SET battery_id='legacy' WHERE battery_id IS NULL")
        conn.execute("UPDATE schema_version SET v=?", (SCHEMA_VERSION,))

    conn.commit()
    ensure_readable(path)
    ipc_dir = os.path.join(os.path.dirname(path), "ipc")
    os.makedirs(ipc_dir, exist_ok=True)
    return conn


def open_ro(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.execute("PRAGMA busy_timeout=2000")
    return conn


def ensure_readable(path: str) -> None:
    """WAL sidecars must be world-readable or readers cannot open the DB.
    Sidecars can appear after later writes, so callers re-run this
    periodically, not just at open."""
    for suffix in ("", "-wal", "-shm"):
        p = path + suffix
        try:
            if os.path.exists(p):
                os.chmod(p, 0o644)
        except OSError:
            pass


def set_state(conn, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO state(key, value) VALUES (?, ?)",
                 (key, value))


def get_state(conn, key: str):
    row = conn.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return row[0] if row else None
