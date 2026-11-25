"""Data sources. LiveSource spawns Apple binaries with FIXED arguments
only (security section 7). FixtureSource replays captured files (dry-run).
--show-process-energy/--show-process-gpu match capture_fixtures.sh: without
them tasks have no energy_impact and attribution is all zeros
(fixture-verified, see tests/fixtures/NOTES.md and test_sources.py)."""
from __future__ import annotations

import subprocess
import time
from typing import Optional

from batmond.gap_tracker import read_clock_snapshot
from batmond.model_specs import lookup_model
from batmond.parsers.charge_policy import read_policy
from batmond.parsers.display_context import read_display_context
from pathlib import Path

from batmond.parsers.smc import read_battery_extras
from batmond.parsers.thermal import aggregate_temps, read_raw_sensors

POWERMETRICS_CMD = [
    "/usr/bin/powermetrics", "--samplers", "tasks,cpu_power,gpu_power,thermal",
    "--show-process-energy", "--show-process-gpu",
    "-i", "1000", "-n", "5", "--format", "plist",
]
IOREG_CMD = ["/usr/sbin/ioreg", "-rn", "AppleSmartBattery", "-a"]
BRIGHTNESS_CMD = ["/usr/libexec/corebrightnessdiag", "status-info"]
PMSET_CMD = ["/usr/bin/pmset", "-g", "assertions"]


class LiveSource:
    def charge_policy(self):
        now = time.monotonic()
        if now >= getattr(self, '_policy_next', 0):
            self._policy = read_policy()
            self._policy_next = now + 60
        return self._policy

    def charger_model(self, design_capacity_mah: float | None = None):
        # Cache only a successful read; a failed sysctl is retried next tick.
        raw_ident = getattr(self, '_model_id', None)
        if raw_ident is None:
            try:
                raw_ident = subprocess.check_output(['/usr/sbin/sysctl', '-n', 'hw.model'], timeout=3).decode().strip()
            except (OSError, subprocess.SubprocessError):
                return {}
            if not raw_ident:
                return {}
            self._model_id = raw_ident
        return lookup_model(raw_ident, design_capacity_mah=design_capacity_mah)

    def powermetrics_burst(self) -> bytes:
        return subprocess.run(POWERMETRICS_CMD, capture_output=True,
                              timeout=30, check=True).stdout

    def ioreg_battery(self) -> bytes:
        return subprocess.run(IOREG_CMD, capture_output=True,
                              timeout=10, check=True).stdout

    def brightness_text(self) -> str:
        try:
            out = subprocess.run(BRIGHTNESS_CMD, capture_output=True,
                                 timeout=10)
            return out.stdout.decode(errors="replace")
        except (OSError, subprocess.SubprocessError):
            return ""

    def assertions_text(self) -> str:
        try:
            out = subprocess.run(PMSET_CMD, capture_output=True, timeout=10)
            return out.stdout.decode(errors="replace")
        except (OSError, subprocess.SubprocessError):
            return ""

    def temps(self) -> dict[str, float | None]:
        return aggregate_temps(read_raw_sensors())

    def smc_battery(self) -> dict:
        return read_battery_extras()

    def display_context(self) -> dict:
        return read_display_context()

    def clock_snapshot(self) -> dict:
        return read_clock_snapshot()

    def health_meta(self) -> dict:
        import json
        meta: dict = {}
        os_build = getattr(self, "_os_build", None)
        if os_build is None:
            try:
                os_build = subprocess.check_output(
                    ["/usr/bin/sw_vers", "-buildVersion"], timeout=3
                ).decode().strip()
                if os_build:
                    self._os_build = os_build
            except (OSError, subprocess.SubprocessError):
                os_build = None
        meta["os_build"] = os_build
        model_info = self.charger_model()
        meta["model_id"] = model_info.get("identifier")
        try:
            raw = subprocess.check_output(
                ["/usr/sbin/system_profiler", "SPPowerDataType", "-json"],
                timeout=6,
                stderr=subprocess.DEVNULL,
            ).decode("utf-8", errors="replace")
            payload = json.loads(raw)
            for row in payload.get("SPPowerDataType", []):
                info = row.get("sppower_battery_health_info")
                if not isinstance(info, dict):
                    continue
                cap = info.get("sppower_battery_health_maximum_capacity")
                if cap is not None:
                    val = float(str(cap).rstrip("%"))
                    if 0 <= val <= 100:
                        meta["macos_capacity_pct"] = val
                meta["macos_condition"] = info.get("sppower_battery_health")
                break
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, AttributeError):
            pass
        return meta


class FixtureSource:
    def charge_policy(self):
        return {}

    def charger_model(self, design_capacity_mah: float | None = None):
        return {}

    def __init__(self, fixtures_dir: str):
        d = Path(fixtures_dir)
        self._pm = (d / "powermetrics_burst.plist").read_bytes()
        self._ioreg = (d / "ioreg_battery.plist").read_bytes()
        b = d / "corebrightnessdiag.txt"
        self._bright = b.read_text(errors="replace") if b.exists() else ""
        self._pmset = (d / "pmset_assertions.txt").read_text()

    def powermetrics_burst(self) -> bytes:
        return self._pm

    def ioreg_battery(self) -> bytes:
        return self._ioreg

    def brightness_text(self) -> str:
        return self._bright

    def assertions_text(self) -> str:
        return self._pmset

    def temps(self) -> dict[str, float | None]:
        return {"soc_temp_c": 45.7, "ssd_temp_c": 37.0}

    def smc_battery(self) -> dict:
        # The ioreg fixtures predate macOS 27.0 and carry LifetimeData.
        return {}

    def display_context(self) -> dict:
        return {"clamshell": False, "external_display": False, "external_names": [], "internal_hz": 120.0}

    def clock_snapshot(self) -> Optional[dict]:
        return None

    def health_meta(self) -> dict:
        return {}
