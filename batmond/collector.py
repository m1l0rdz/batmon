"""Collection loops (design 5.1). One tick = 15s. Every 4th tick runs the
powermetrics burst (60s cadence). Slow system_profiler steps are staggered onto
separate ticks so they never stack onto powermetrics. Every step is individually
wrapped: one failing iteration never kills the daemon."""
from __future__ import annotations

import json
import logging
import os
import time

from batmond import db as db_mod
from batmond.anomalies import check as check_anomalies
from batmond.attribution import attribute_minute
from batmond.forecast import Forecaster, store as store_forecast
from batmond.gap_tracker import GapTracker
from batmond.parsers.assertions import parse_assert_awake
from batmond.parsers.brightness import parse_brightness
from batmond.parsers.ioreg_battery import parse_ioreg_battery
from batmond.parsers.powermetrics import average_burst, parse_burst
from batmond import cell_diagnostics, chargers
from batmond.parsers.charger import parse_charger
from batmond.rollup import (day_key, prune, rollup_daily, rollup_hourly,
                            snapshot_health)
from batmond.sessions import SessionTracker
from batmond.stdlib_guard import interpreter_replaced

log = logging.getLogger("batmond")

PM_FAIL_BACKOFF_BASE = 60
PM_FAIL_BACKOFF_MAX = 600


class Collector:
    def __init__(self, conn, source, db_path, tz=None):
        self.conn = conn
        self.source = source
        self.db_path = db_path
        self.tz = tz
        self.sessions = SessionTracker(conn)
        self.forecaster = Forecaster()
        self.gap_tracker = GapTracker()
        self._tick_no = 0
        self._last_hour = None
        self._last_sample = None
        self._display_ctx = None
        self._pm_fails = 0
        self._pm_skip_until = 0
        self._health_day = None

    def tick(self, now_ts: int) -> None:
        prev_on_ac = self._last_sample.on_ac if self._last_sample is not None else None
        if self._tick_no % 20 == 6 or self._display_ctx is None:
            self._display_step(now_ts)
        self._battery_step(now_ts)
        if (
            self._last_sample is not None
            and prev_on_ac is not None
            and self._last_sample.on_ac != prev_on_ac
            and self._tick_no % 20 != 6
        ):
            self._display_step(now_ts)
        if self._tick_no % 4 == 0:
            self._powermetrics_step(now_ts)
        if self._tick_no % 20 == 2:
            self._devices_step(now_ts)
        if self._tick_no % 20 == 10:
            self._radios_step(now_ts)
        if self._tick_no % 60 == 0:
            try:
                check_anomalies(self.conn, now_ts, self.tz)
            except Exception:
                log.exception("anomalies check failed")
        self._heartbeat_step()
        self._maintenance_step(now_ts)
        self._ipc_step()

    def _ipc_step(self) -> None:
        from batmond.ipc import process_commands
        try:
            spool_dir = os.path.join(os.path.dirname(self.db_path), "ipc") if self.db_path else None
            process_commands(self.conn, spool_dir=spool_dir)
        except Exception:
            log.exception("ipc step failed")

    def _devices_step(self, now_ts):
        try:
            from batmond.parsers.devices import get_connected_devices
            devs = get_connected_devices()
            db_mod.set_state(self.conn, "connected_devices", json.dumps(devs))
        except Exception:
            log.exception("devices step failed")

    def _display_step(self, now_ts):
        fn = getattr(self.source, "display_context", None)
        if fn is None:
            self._display_ctx = {}
            return
        try:
            ctx = fn() or {}
            self._display_ctx = ctx
            db_mod.set_state(self.conn, "display_context", json.dumps(dict(ctx, ts=now_ts)))
        except Exception:
            if self._display_ctx is None:
                self._display_ctx = {}
            log.exception("display context step failed")

    def _radios_step(self, now_ts):
        if self._last_sample and self._last_sample.on_ac:
            return
        from batmond.parsers.radios import parse_radios
        try:
            warnings = parse_radios()
            if warnings:
                warnings_dict = [{"ts": now_ts, "reason": w} for w in warnings]
                db_mod.set_state(self.conn, "radio_warnings", json.dumps(warnings_dict))
            else:
                db_mod.set_state(self.conn, "radio_warnings", "[]")
        except Exception:
            log.exception("radios step failed")

    def _heartbeat_step(self):
        now_ts = int(time.time())
        try:
            db_mod.set_state(self.conn, "heartbeat", str(now_ts))
            self.conn.commit()
            db_mod.ensure_readable(self.db_path)
        except Exception:
            log.exception("heartbeat failed")
        self._tick_no += 1

    def _battery_step(self, now_ts):
        try:
            raw_battery = self.source.ioreg_battery()
            s = parse_ioreg_battery(raw_battery, now_ts)
            if s.temp_c is None:
                # macOS 27.0 dropped ioreg Temperature; the HID fuel-gauge
                # sensor still reports it. A failed read leaves it unknown.
                try:
                    s.temp_c = self.source.temps().get("battery_temp_c")
                except Exception:
                    log.exception("battery temperature read failed")
            if s.cell_voltage_mv is None or s.operating_time_hours is None:
                # macOS 27.0 dropped CellVoltage/LifetimeData from ioreg;
                # AppleSMC still publishes them. Only fill what is missing.
                try:
                    for name, value in self.source.smc_battery().items():
                        if getattr(s, name) is None:
                            setattr(s, name, value)
                except Exception:
                    log.exception("SMC battery read failed")
            brightness = parse_brightness(self.source.brightness_text())
            awake = parse_assert_awake(self.source.assertions_text())
            disp = self._display_ctx or {}
            clam_val = None if disp.get("clamshell") is None else int(bool(disp.get("clamshell")))
            ext_val = None if "external_display" not in disp else int(bool(disp.get("external_display")))
            self.conn.execute(
                "INSERT OR REPLACE INTO battery_samples(ts, soc_pct,"
                " current_ma, voltage_mv, watts, is_charging, on_ac,"
                " temp_c, brightness_pct, assert_awake, clamshell, ext_display)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (s.ts, s.soc_pct, s.current_ma, s.voltage_mv, s.watts,
                 int(s.is_charging), int(s.on_ac), s.temp_c, brightness,
                 int(awake), clam_val, ext_val))
            self.conn.execute("SAVEPOINT gap_sample")
            try:
                snap_fn = getattr(self.source, "clock_snapshot", None)
                snap = snap_fn() if snap_fn is not None else None
                if snap:
                    self.gap_tracker.observe(
                        self.conn, s,
                        uptime_sec=snap.get("uptime_sec"),
                        boot_ts=snap.get("boot_ts"),
                        pid=snap.get("pid", os.getpid()),
                    )
                else:
                    # Synthetic dry-run / fixture sources pass None for clock_snapshot;
                    # advance synthetic uptime with sample.ts so non-sleep gaps classify cleanly.
                    self.gap_tracker.observe(
                        self.conn, s, uptime_sec=float(s.ts), boot_ts=1, pid=os.getpid()
                    )
            except Exception:
                self.conn.execute("ROLLBACK TO gap_sample")
                log.exception("gap tracker failed")
            finally:
                self.conn.execute("RELEASE gap_sample")
            cell_diagnostics.record(self.conn, s)
            # Optional charger telemetry cannot interrupt core battery collection.
            self.conn.execute('SAVEPOINT charger_sample')
            try:
                observation = parse_charger(raw_battery)
                model_fn = getattr(self.source, "charger_model", None)
                if model_fn is not None:
                    try:
                        observation['model'] = model_fn(s.design_capacity_mah)
                    except TypeError:
                        observation['model'] = model_fn()
                else:
                    observation['model'] = {}
                observation['display_context'] = disp
                policy_fn = getattr(self.source, "charge_policy", None)
                chargers.record(self.conn, s, observation, policy_fn() if policy_fn else {})
            except Exception:
                self.conn.execute('ROLLBACK TO charger_sample')
                log.exception('charger observation failed')
            finally:
                self.conn.execute('RELEASE charger_sample')
            db_mod.set_state(self.conn, "health_now", json.dumps({
                "ts": s.ts, "cycle_count": s.cycle_count,
                "design_cycle_count": s.design_cycle_count,
                "max_capacity_pct": s.max_capacity_pct,
                "design_capacity_mah": s.design_capacity_mah,
                "raw_max_capacity_mah": s.raw_max_capacity_mah,
                "raw_current_capacity_mah": s.raw_current_capacity_mah,
                "cell_voltage_mv": s.cell_voltage_mv,
                "lifetime_temp_min": s.lifetime_temp_min,
                "lifetime_temp_max": s.lifetime_temp_max,
                "lifetime_temp_avg": s.lifetime_temp_avg,
                "operating_time_hours": s.operating_time_hours,
                "lifetime_max_charge_ma": s.lifetime_max_charge_ma,
                "lifetime_max_discharge_ma": s.lifetime_max_discharge_ma,
                "lifetime_pack_max_mv": s.lifetime_pack_max_mv,
                "lifetime_pack_min_mv": s.lifetime_pack_min_mv,
                "lifetime_cell_max_mv": s.lifetime_cell_max_mv,
                "lifetime_cell_min_mv": s.lifetime_cell_min_mv}))

            # Auto LPM check
            auto_lpm = db_mod.get_state(self.conn, "auto_lpm_threshold")
            if auto_lpm is not None:
                threshold = int(auto_lpm)
                if threshold > 0 and s.soc_pct <= threshold and not s.on_ac:
                    cur_lpm = db_mod.get_state(self.conn, "lpm")
                    if cur_lpm != "1":
                        from batmond import lpm
                        lpm.set_low_power_mode(True)
                        db_mod.set_state(self.conn, "lpm", "1")
                        log.info(f"Auto LPM triggered (soc {s.soc_pct} <= {threshold})")

            self.conn.commit()
            self.sessions.feed(s.ts, s.soc_pct, s.on_ac, s.is_charging)
            store_forecast(self.conn, self.forecaster.update(s))
            self._last_sample = s
        except Exception:
            log.exception("battery step failed")

    def _powermetrics_step(self, now_ts):
        if now_ts < self._pm_skip_until:
            return
        try:
            burst = self.source.powermetrics_burst()
            avg = average_burst(parse_burst(burst))
            temps = self.source.temps()
            self._pm_fails = 0
        except Exception:
            self._pm_fails += 1
            log.exception("powermetrics failed (%d consecutive)",
                          self._pm_fails)
            if self._pm_fails >= 3:
                delay = min(PM_FAIL_BACKOFF_BASE
                            * 2 ** (self._pm_fails - 2),
                            PM_FAIL_BACKOFF_MAX)
                self._pm_skip_until = now_ts + delay
            return
        try:
            minute = now_ts - now_ts % 60
            self.conn.execute(
                "INSERT OR REPLACE INTO component_power(ts_minute, cpu_mw,"
                " gpu_mw, ane_mw, dram_mw, package_mw, thermal_pressure, soc_temp_c, ssd_temp_c)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (minute, avg.cpu_mw, avg.gpu_mw, avg.ane_mw, avg.dram_mw,
                 avg.package_mw, avg.thermal_pressure, temps.get("soc_temp_c"), temps.get("ssd_temp_c")))
            for a in attribute_minute(avg.package_mw, avg.procs):
                self.conn.execute(
                    "INSERT OR REPLACE INTO app_energy(ts_minute, app,"
                    " pid_count, energy_impact, cpu_ms_per_s, gpu_ms_per_s,"
                    " attributed_mwh) VALUES (?,?,?,?,?,?,?)",
                    (minute, a.app, a.pid_count, a.energy_impact,
                     a.cpu_ms_per_s, a.gpu_ms_per_s, a.attributed_mwh))
            self.conn.commit()
        except Exception:
            log.exception("powermetrics store failed")

    def _maintenance_step(self, now_ts):
        hour = now_ts - now_ts % 3600

        # One health snapshot per local day, including the day the daemon
        # starts (INSERT OR IGNORE keeps it idempotent across restarts).
        day = day_key(now_ts, self.tz)
        if self._last_sample is not None and day != self._health_day:
            try:
                meta_fn = getattr(self.source, "health_meta", None)
                meta = meta_fn() if meta_fn is not None else {}
                snapshot_health(self.conn, self._last_sample, now_ts,
                                self.tz, health_meta=meta)
                self._health_day = day
            except Exception:
                log.exception("health snapshot failed")

        if self._last_hour is None:
            self._last_hour = hour
            return
        if hour == self._last_hour:
            return
        self._last_hour = hour
        for fn in (lambda: rollup_hourly(self.conn, now_ts),
                   lambda: rollup_daily(self.conn, now_ts, self.tz),
                   lambda: prune(self.conn, now_ts)):
            try:
                fn()
            except Exception:
                log.exception("maintenance step failed")

    def run_forever(self):
        # Exit cleanly when Python is upgraded under us; launchd KeepAlive
        # restarts the daemon on the new interpreter.
        while not interpreter_replaced():
            start = time.time()
            self.tick(int(start))
            time.sleep(max(0.0, 15.0 - (time.time() - start)))
        log.warning("Python install changed; exiting for launchd restart")

    def run_dry(self, ticks: int):
        start = int(time.time()) - ticks * 15
        for i in range(ticks):
            self.tick(start + i * 15)
        rollup_hourly(self.conn, int(time.time()))
        rollup_daily(self.conn, int(time.time()), self.tz)
