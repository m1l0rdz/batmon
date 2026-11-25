"""batmon-web: read-only DB, localhost binding in uvicorn arguments.
The four explicit POST routes retain their existing system-action boundary.
"""
import os
import re
import sqlite3
import time
import subprocess
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Literal

from urllib.parse import urlparse
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from batmond.db import open_ro
from batmon_web import queries, cell_diagnostics, chargers
from batmon_web import advisor, insights, workbench
from batmon_web.awake import AwakeManager

STATIC = Path(__file__).parent / "static"
ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]", "::1", "testserver"})
CSP_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; connect-src 'self'; object-src 'none'; "
    "frame-ancestors 'none'; base-uri 'self'"
)


def _host_only(raw_host: str) -> str:
    h = raw_host.strip().lower()
    if h.startswith("["):
        end = h.find("]")
        return h[: end + 1] if end != -1 else h
    return h.split(":", 1)[0]


class AwakeBody(BaseModel):
    on: bool


def create_app(db_path: str,
               caffeinate_bin: str = "/usr/bin/caffeinate",
               lifespan=None) -> FastAPI:
    awake = AwakeManager(binary=caffeinate_bin)

    @asynccontextmanager
    async def app_lifespan(app):
        # uvicorn re-raises SIGTERM after shutdown, so atexit never runs;
        # stop caffeinate here or it outlives every service restart.
        try:
            if lifespan is None:
                yield
            else:
                async with lifespan(app):
                    yield
        finally:
            awake.set(False)

    app = FastAPI(title="batmon", lifespan=app_lifespan)
    recent_cache = {}

    @app.middleware("http")
    async def localhost_security_guard(request: Request, call_next):
        raw_host = request.headers.get("host", "")
        if raw_host and _host_only(raw_host) not in ALLOWED_HOSTS:
            return JSONResponse({"detail": "forbidden host"}, status_code=403)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            sec_site = request.headers.get("sec-fetch-site", "").lower()
            if sec_site == "cross-site":
                return JSONResponse({"detail": "cross-site request refused"}, status_code=403)
            origin = request.headers.get("origin")
            if origin is not None:
                parsed = urlparse(origin)
                origin_host = (parsed.hostname or "").lower()
                if parsed.scheme != "http" or origin_host not in {"127.0.0.1", "localhost", "::1", "testserver"}:
                    return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
        response = await call_next(request)
        response.headers.setdefault("Content-Security-Policy", CSP_POLICY)
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    @contextmanager
    def db():
        try:
            conn = open_ro(db_path)
        except sqlite3.OperationalError:
            raise HTTPException(503, "database unavailable")
        try:
            yield conn
        except sqlite3.OperationalError:
            raise HTTPException(503, "database unavailable")
        finally:
            conn.close()

    @app.get("/api/now")
    def now(reserve: int = 20):
        # Literal[int] rejects query strings in this pydantic; one whitelist.
        if reserve not in (10, 20, 30):
            raise HTTPException(422, 'reserve must be 10, 20 or 30')
        with db() as conn:
            sample = queries.latest_sample(conn)
            if sample is None:
                raise HTTPException(503, "no data yet")
            now_ts = int(time.time())
            chg_cur = chargers.overview(conn, now_ts, days=7).get("current")
            return {"sample": sample,
                    "staleness_sec": now_ts - sample["ts"],
                    "forecast": queries.forecast(conn),
                    "runtime": insights.runtime_estimate(conn, now_ts, reserve),
                    "top_apps": queries.top_apps_last_hour(conn, now_ts),
                    "component": queries.latest_component(conn),
                    "health": queries.health_now(conn),
                    "devices": queries.connected_devices(conn),
                    "display_context": queries.display_context_now(conn),
                    "charger_current": chg_cur,
                    "latest_sleep_window": queries.latest_sleep_window(conn),
                    "session": queries.current_session(conn, now_ts),
                    "awake": awake.is_on(),
                    "charge_limit": queries.charge_limit_status(conn, now_ts),
                    "recent_watts": queries.recent_watts(conn, now_ts),
                    "lpm": queries.get_state_val(conn, "lpm"),
                    "radio_warnings": queries.radio_warnings(conn),
                    "dark_wakes": queries.dark_wakes(conn),
                    "frequent_culprit": queries.frequent_culprit(conn),
                    "score": _score_light(conn, now_ts)}

    def _score_light(conn, now_ts):
        s = advisor.compute_score(queries.charging_habits(conn, now_ts),
                                  queries.health(conn))
        return {"score": s["score"], "grade": s["grade"]}

    @app.get("/api/history")
    def history(range: Literal["24h", "7d", "30d", "90d"] = "24h"):
        with db() as conn:
            now_ts = int(time.time())
            d = queries.history(conn, range, now_ts)
            start = now_ts - {"24h": 1, "7d": 7, "30d": 30, "90d": 90}[range] * 86400
            d['events'] = insights.power_events(conn, start, now_ts)
            return d

    @app.get("/api/apps")
    def apps(range: Literal["1h", "8h", "24h", "7d", "30d"] = "24h",
             include_system: bool = False):
        with db() as conn:
            return queries.apps(conn, range, int(time.time()),
                                include_system)

    @app.get("/api/energy")
    def energy(range: Literal["24h", "7d", "30d"] = "24h"):
        with db() as conn:
            return queries.energy(conn, range, int(time.time()))

    @app.get("/api/insights")
    def insights_view(range: Literal["24h", "7d", "30d", "90d"] = "7d"):
        with db() as conn:
            return insights.overview(conn, int(time.time()), {"24h": 1, "7d": 7, "30d": 30, "90d": 90}[range])

    @app.get("/api/status")
    def status():
        with db() as conn:
            d = queries.status(conn, int(time.time()))
        size = 0
        for suffix in ("", "-wal"):
            try:
                size += os.path.getsize(db_path + suffix)
            except OSError:
                pass
        d["db_size_bytes"] = size
        return d

    @app.get("/api/workbench")
    def workbench_view(hours: int = 24):
        if hours not in (24, 48):
            raise HTTPException(422, 'hours must be 24 or 48')
        now_ts = int(time.time())
        # Raw samples arrive every 15 s and views poll every minute: reuse one
        # computation per minute instead of rescanning all retained rows.
        key = (hours, now_ts // 60)
        hit = recent_cache.get(hours)
        if hit is not None and hit[0] == key:
            return hit[1]
        with db() as conn:
            value = workbench.recent_observations(conn, now_ts, hours)
        recent_cache[hours] = (key, value)
        return value

    @app.get("/api/experiment")
    def experiment_view(start: int, split: int, end: int):
        now_ts = int(time.time())
        if start < now_ts - 48 * 3600 or end > now_ts + 5:
            raise HTTPException(422, 'Experiment must be inside the retained 48-hour history and end no later than now.')
        with db() as conn:
            try:
                return workbench.experiment(conn, start, split, end)
            except ValueError as exc:
                raise HTTPException(422, str(exc))

    @app.get("/api/health")
    def health():
        with db() as conn:
            return queries.health(conn)

    @app.get("/api/health/cells")
    def cell_history(range: Literal["24h", "7d", "30d", "90d", "1y"] = "24h"):
        with db() as conn:
            return cell_diagnostics.history(conn, int(time.time()), range)

    @app.get("/api/health/forecast")
    def health_forecast():
        with db() as conn:
            return queries.health_prediction(conn)

    @app.get("/api/chargers")
    def charger_overview(days: int = 30):
        if days not in (7, 30, 90):
            raise HTTPException(422, 'days must be 7, 30 or 90')
        with db() as conn:
            return chargers.overview(conn, int(time.time()), days)

    @app.get("/api/chargers/sessions/{session_id}")
    def charger_session(session_id: int):
        with db() as conn:
            data = chargers.session(conn, session_id)
            if data is None:
                raise HTTPException(404, 'session not found')
            return data

    @app.get("/api/chargers/compare")
    def charger_compare(a: int, b: int):
        with db() as conn:
            return chargers.compare(conn, a, b)

    @app.get("/api/charging")
    def charging():
        with db() as conn:
            return queries.charging(conn)

    @app.get("/api/habits")
    def habits():
        with db() as conn:
            return queries.charging_habits(conn, int(time.time()))

    def advice_ctx(conn, now_ts, habits, analysis=None, charger_ov=None):
        chg = charger_ov if charger_ov is not None else chargers.overview(conn, now_ts, days=30)
        standby = (analysis or {}).get("current", {}).get("standby")
        if standby is None:
            sw = queries.sleep_windows_in_range(conn, now_ts - 30 * 86400, now_ts)
            rates = [w["pct_per_hour"] for w in sw if w.get("pct_per_hour") is not None]
            from statistics import median
            standby = {"window_count": len(sw), "median_pct_per_h": median(rates) if rates else None}
        return {
            "habits": habits,
            "top_apps": queries.apps(conn, "24h", now_ts),
            "frequent_culprit": queries.frequent_culprit(conn),
            "avg_brightness_7d": queries.avg_brightness_7d(conn, now_ts),
            "charge_limit": queries.charge_limit_status(conn, now_ts),
            "charger_patterns": chg.get("patterns") or [],
            "standby": standby,
            "health": (analysis or {}).get("health") or insights.health_summary(conn, now_ts),
        }

    @app.get("/api/advisor")
    def advisor_view():
        with db() as conn:
            now_ts = int(time.time())
            habits = queries.charging_habits(conn, now_ts)
            score = advisor.compute_score(habits, queries.health(conn))
            ctx = advice_ctx(conn, now_ts, habits)
            cards = advisor.care_cards(ctx)
            return {"score": score["score"], "grade": score["grade"],
                    "components": score["components"],
                    "available_weight": score["available_weight"],
                    "observed_h": score["observed_h"],
                    "score_kind": score["score_kind"],
                    "recommendations": cards,
                    "care_cards": cards,
                    "habits": habits}

    @app.get("/api/report")
    def report(range: Literal["7d", "30d", "90d"] = "7d"):
        with db() as conn:
            now_ts = int(time.time())
            days = {"7d": 7, "30d": 30, "90d": 90}[range]
            d = {}
            habits = queries.charging_habits(conn, now_ts)
            s = advisor.compute_score(habits, queries.health(conn))
            d["score"] = s["score"]
            d["grade"] = s["grade"]
            d["score_kind"] = s["score_kind"]
            d["analysis"] = insights.overview(conn, now_ts, days)
            p = d['analysis']['current']
            # Legacy summary fields now describe exactly the selected window.
            for key in ('wh_in', 'wh_out', 'on_battery_h', 'on_ac_h'):
                d[key] = p[key]
            d['since_ts'] = p['start_ts']
            d['until_ts'] = p['end_ts']
            d['top_apps'] = insights.report_apps(conn, p['start_ts'], p['end_ts'])
            d.update(insights.report_context(conn, p['start_ts'], p['end_ts']))
            chg_ov = chargers.overview(conn, now_ts, days=days)
            ctx = advice_ctx(conn, now_ts, habits, analysis=d["analysis"], charger_ov=chg_ov)
            cards = advisor.care_cards(ctx)
            d["recommendations"] = cards
            d["care_cards"] = cards
            tl = queries.history(conn, range, now_ts)
            tl["events"] = insights.power_events(conn, tl["window_start_ts"], now_ts)
            d["timeline"] = tl
            d["charger_setups"] = {
                "available": chg_ov.get("available", False),
                "current": chg_ov.get("current"),
                "patterns": chg_ov.get("patterns") or [],
                "sessions": (chg_ov.get("sessions") or [])[:50],
                "days": days,
            }
            d["sleep_windows"] = p["standby"]["windows"]
            tz_name = time.tzname[time.daylight] if time.daylight else time.tzname[0]
            d["export_meta"] = {
                "range": range,
                "generated_ts": now_ts,
                "install_started_ts": p.get("install_started_ts"),
                "timezone": tz_name,
                "method_version": p.get("rollup_version_mix", "v2"),
                "coverage_pct": p.get("coverage_pct", 0.0),
                "since_install_coverage_pct": p.get("since_install_coverage_pct"),
                "observed_h": p.get("observed_h", 0.0),
                "battery_id": d["analysis"]["health"].get("battery_id", "legacy"),
                "redacted_identifiers": True,
            }
            return d

    @app.get("/api/anomalies")
    def anomalies(since: int = 0):
        with db() as conn:
            return queries.anomalies_since(conn, since)

    @app.post("/api/awake")
    def set_awake(body: AwakeBody):
        return {"awake": awake.set(body.on)}

    @app.get("/api/charge_limit")
    def charge_limit():
        # Read-only mirror. macOS enforces the native 80% limit; batmon reports
        # the level and whether it is holding. batmon cannot set the limit - the
        # user toggles it in System Settings (opened via /api/open_battery_settings).
        with db() as conn:
            return queries.charge_limit_status(conn, int(time.time()))

    @app.post("/api/open_battery_settings")
    def open_battery_settings(request: Request):
        # No request body means this is a CORS "simple" request that a visited
        # web page could POST cross-origin without a preflight. Require a custom
        # header (which forces a preflight our no-CORS server never approves) so
        # only the same-origin dashboard / menu app can trigger it.
        if request.headers.get("x-batmon-client") != "1":
            raise HTTPException(403, "missing client header")
        # User-level convenience: open the Battery pane so the user can flip the
        # native limit. Same class as the caffeinate/awake action - runs in the
        # user's session, no root, no DB write, fixed URL (no input).
        subprocess.run(
            ["/usr/bin/open",
             "x-apple.systempreferences:com.apple.Battery-Settings.extension"],
            check=False)
        return {"ok": True}

    class AppActionBody(BaseModel):
        app: str
        action: Literal["pause", "resume", "kill"]

    # Never signal batmon's own processes or critical macOS GUI/session services:
    # `pkill -f` matches the command line, so overly short names, slashes, or
    # session daemons must be rejected before invoking pkill.
    SELF_GUARD = ("caffeinate", "uvicorn", "batmon", "batmond",
                  "python", "python3")
    CRITICAL_MACOS_GUARD = frozenset({
        "windowserver", "loginwindow", "finder", "dock", "systemuiserver",
        "launchd", "kernel_task", "powerd", "securityd", "opendirectoryd",
    })

    @app.post("/api/apps/action")
    def app_action(body: AppActionBody):
        sig = {"pause": "-STOP", "resume": "-CONT", "kill": "-TERM"}[body.action]
        name = body.app.strip()
        low = name.lower()
        if (
            len(name) < 2
            or len(name) > 120
            or "/" in name
            or any(ord(ch) < 32 for ch in name)
            or low in SELF_GUARD
            or low in CRITICAL_MACOS_GUARD
            or any(g in low for g in SELF_GUARD)
        ):
            raise HTTPException(400, "refusing to signal that process")
        # re.escape so regex metacharacters in a process name are matched
        # literally (a crafted name cannot broaden the `pkill -f` pattern).
        subprocess.run(["/usr/bin/pkill", sig, "-f", re.escape(name)],
                       check=False)
        return {"success": True, "app": body.app, "action": body.action}

    class CmdBody(BaseModel):
        cmd: str
        args: dict = {}

    @app.post("/api/cmd")
    def post_cmd(body: CmdBody):
        if body.cmd not in ("lpm", "auto_lpm_threshold"):
            raise HTTPException(400, "Invalid command")
        if body.cmd == "lpm":
            if "enabled" not in body.args or not isinstance(body.args["enabled"], bool):
                raise HTTPException(400, "Invalid args for lpm")
        elif body.cmd == "auto_lpm_threshold":
            pct = body.args.get("pct")
            if not isinstance(pct, int) or isinstance(pct, bool) or pct < 0 or pct > 100:
                raise HTTPException(400, "Invalid args for auto_lpm_threshold")
        from batmon_web.api_cmd import spool_command
        try:
            filename = spool_command(body.cmd, body.args)
        except OSError:
            raise HTTPException(503, "IPC spool unavailable")
        return {"success": True, "spooled_file": filename}

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
