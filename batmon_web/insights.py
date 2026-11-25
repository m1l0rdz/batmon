"""Read-only, explicitly bounded analytics over existing observations.

Coverage is collection time, not uptime. App estimates and battery energy
have different measurement boundaries and are deliberately not reconciled.
"""
from datetime import datetime, timedelta
from statistics import median

from batmond.model_specs import nominal_pack_wh
from batmon_web import health_diagnostics, queries, system_health


def _nominal_wh_for_db(conn) -> float | None:
    h_now = queries.health_now(conn) or {}
    design_mah = h_now.get('design_capacity_mah')
    if not design_mah:
        h_rows = queries.health(conn)
        if h_rows:
            design_mah = h_rows[-1].get('design_capacity_mah')
    return nominal_pack_wh(None, design_mah)


def period_summary(conn, start, end):
    rh_cols = queries._table_cols(conn, 'rollup_hourly_battery')
    has_v2 = 'rollup_version' in rh_cols and 'power_observed_sec' in rh_cols
    if has_v2:
        rows = conn.execute(
            'SELECT hour, wh_in, wh_out, on_battery_sec, on_ac_sec, avg_watts, '
            'COALESCE(rollup_version, 1), power_observed_sec, high_soc_warm_sec, '
            'hot_charge_sec, ac_soc_ge95_sec, ac_soc_80_95_sec, bat_soc_lt20_sec, clamshell_ac_sec '
            'FROM rollup_hourly_battery WHERE hour >= ? AND hour < ? ORDER BY hour',
            (start, end),
        ).fetchall()
    else:
        rows = [
            r + (1, None, None, None, None, None, None, None)
            for r in conn.execute(
                'SELECT hour, wh_in, wh_out, on_battery_sec, on_ac_sec, avg_watts '
                'FROM rollup_hourly_battery WHERE hour >= ? AND hour < ? ORDER BY hour',
                (start, end),
            ).fetchall()
        ]

    bat = ac = pure_seconds = pure_power_sec = pure_watt_seconds = power_obs_sec = 0.0
    energy_in = energy_out = None
    versions = set()
    exp_sums = {
        'high_soc_warm_sec': 0.0,
        'hot_charge_sec': 0.0,
        'ac_ge95_sec': 0.0,
        'ac_80_95_sec': 0.0,
        'bat_lt20_sec': 0.0,
        'clamshell_ac_sec': 0.0,
    }
    has_v2_exposure = False

    daily = {}
    day = datetime.fromtimestamp(start).date()
    last_day = datetime.fromtimestamp(end - 1).date()
    while day <= last_day:
        key = day.isoformat()
        daily[key] = dict(day=key, wh_in=None, wh_out=None,
                          observed_h=0.0, on_battery_h=0.0, on_ac_h=0.0)
        day += timedelta(days=1)

    for (
        ts, wi, wo, bs, ads, avg_watts, rver, p_sec,
        warm_s, hot_s, ge95_s, b80_95_s, lt20_s, clam_s,
    ) in rows:
        bs, ads = bs or 0, ads or 0
        if bs + ads <= 0:
            continue
        versions.add(int(rver or 1))
        if avg_watts is None:
            wi = wo = None
        day_str = datetime.fromtimestamp(ts).date().isoformat()
        if day_str not in daily:
            daily[day_str] = dict(day=day_str, wh_in=None, wh_out=None,
                                  observed_h=0.0, on_battery_h=0.0, on_ac_h=0.0)
        d = daily[day_str]
        bat += bs
        ac += ads
        if p_sec is not None:
            power_obs_sec += p_sec
        elif avg_watts is not None:
            power_obs_sec += bs + ads
        if wi is not None:
            energy_in = (energy_in or 0) + wi
            d['wh_in'] = (d['wh_in'] or 0) + wi
        if wo is not None:
            energy_out = (energy_out or 0) + wo
            d['wh_out'] = (d['wh_out'] or 0) + wo
        d['observed_h'] += (bs + ads) / 3600
        d['on_battery_h'] += bs / 3600
        d['on_ac_h'] += ads / 3600
        if bs > 0 and ads == 0 and avg_watts is not None:
            dur_w = p_sec if (p_sec is not None and p_sec > 0) else bs
            pure_seconds += bs
            pure_power_sec += dur_w
            pure_watt_seconds += max(0, -avg_watts) * dur_w
        if int(rver or 1) >= 2:
            has_v2_exposure = True
            exp_sums['high_soc_warm_sec'] += warm_s or 0.0
            exp_sums['hot_charge_sec'] += hot_s or 0.0
            exp_sums['ac_ge95_sec'] += ge95_s or 0.0
            exp_sums['ac_80_95_sec'] += b80_95_s or 0.0
            exp_sums['bat_lt20_sec'] += lt20_s or 0.0
            exp_sums['clamshell_ac_sec'] += clam_s or 0.0

    observed = (bat + ac) / 3600
    pack_wh = _nominal_wh_for_db(conn)
    efc_out = (energy_out / pack_wh) if (energy_out is not None and pack_wh and pack_wh > 0) else None
    inst_ts = queries.install_started_ts(conn)
    eff_start = max(start, inst_ts) if inst_ts is not None else start
    since_inst_span = max(0, end - eff_start)
    since_inst_cov = (
        min(100.0, (bat + ac) / since_inst_span * 100.0)
        if inst_ts is not None and since_inst_span > 0
        else None
    )

    sw = queries.sleep_windows_in_range(conn, start, end)
    rates = [w['pct_per_hour'] for w in sw if w.get('pct_per_hour') is not None]
    standby = dict(
        window_count=len(sw),
        median_pct_per_h=median(rates) if rates else None,
        worst_pct_per_h=max(rates) if rates else None,
        windows=sw[:20],
    )

    version_mix = (
        'none' if not versions else
        'v2' if versions == {2} else
        'legacy_v1' if versions == {1} else
        'mixed'
    )
    method_text = (
        'Duration-weighted v2 interval integration over measured-power seconds (gaps >90s and source switches excluded).'
        if version_mix == 'v2'
        else 'Observed hourly power averages weighted by collected battery time. '
             'Pure battery hours only; legacy rows do not retain within-hour sensor denominators. '
             'Energy totals cover available readings and may be incomplete.'
    )

    return dict(
        start_ts=start,
        end_ts=end,
        install_started_ts=inst_ts,
        has_data=observed > 0,
        wh_in=energy_in if observed else None,
        wh_out=energy_out if observed else None,
        efc_out=efc_out,
        nominal_pack_wh=pack_wh,
        on_battery_h=bat / 3600,
        on_ac_h=ac / 3600,
        observed_h=observed,
        power_observed_h=power_obs_sec / 3600,
        coverage_pct=min(100.0, (bat + ac) / (end - start) * 100) if end > start else 0.0,
        since_install_coverage_pct=since_inst_cov,
        pure_battery_h=pure_seconds / 3600,
        battery_only_watts=(
            pure_watt_seconds / pure_power_sec
            if pure_seconds >= 7200 and pure_power_sec > 0
            else None
        ),
        power_method=method_text,
        rollup_version_mix=version_mix,
        standby=standby,
        exposure=dict(
            available=has_v2_exposure,
            high_soc_warm_h=(exp_sums['high_soc_warm_sec'] / 3600) if has_v2_exposure else None,
            hot_charge_h=(exp_sums['hot_charge_sec'] / 3600) if has_v2_exposure else None,
            ac_ge95_h=(exp_sums['ac_ge95_sec'] / 3600) if has_v2_exposure else None,
            ac_80_95_h=(exp_sums['ac_80_95_sec'] / 3600) if has_v2_exposure else None,
            bat_lt20_h=(exp_sums['bat_lt20_sec'] / 3600) if has_v2_exposure else None,
            clamshell_ac_h=(exp_sums['clamshell_ac_sec'] / 3600) if has_v2_exposure else None,
        ),
        daily=list(daily.values()),
    )


def _change(current, previous):
    if current is None or previous is None or previous <= 0:
        return None
    return (current - previous) / previous * 100


LIFETIME_FIELDS = (
    'lifetime_temp_min', 'lifetime_temp_max', 'lifetime_temp_avg',
    'operating_time_hours', 'lifetime_max_charge_ma',
    'lifetime_max_discharge_ma', 'lifetime_pack_max_mv',
    'lifetime_pack_min_mv', 'lifetime_cell_max_mv', 'lifetime_cell_min_mv',
)


def health_summary(conn, now_ts):
    today = datetime.fromtimestamp(now_ts).date()
    full_table = [r for r in queries.health(conn) if r['day'] <= today.isoformat()]
    distinct_bids = {r.get('battery_id') or 'legacy' for r in full_table}
    active_bid = (full_table[-1].get('battery_id') or 'legacy') if full_table else 'legacy'
    all_rows = [r for r in full_table if (r.get('battery_id') or 'legacy') == active_bid]
    rows = [r for r in all_rows if r['max_capacity_pct'] is not None]
    latest = queries.health_now(conn) or {}

    recent = [
        r['max_capacity_pct'] for r in rows
        if (today - timedelta(days=6)).isoformat() <= r['day']
    ]
    prior = [
        r['max_capacity_pct'] for r in rows
        if (today - timedelta(days=13)).isoformat() <= r['day'] < (today - timedelta(days=6)).isoformat()
    ]
    weekly = {}
    for r in rows:
        day_obj = datetime.strptime(r['day'], '%Y-%m-%d').date()
        monday = (day_obj - timedelta(days=day_obj.weekday())).isoformat()
        weekly.setdefault(monday, []).append(r['max_capacity_pct'])

    os_markers = []
    prev_build = None
    for r in all_rows:
        b = r.get('os_build')
        if b:
            if prev_build is not None and b != prev_build:
                os_markers.append({'day': r['day'], 'os_build': b})
            prev_build = b

    native_history = [
        {
            'day': r['day'],
            'macos_capacity_pct': r['macos_capacity_pct'],
            'macos_condition': r.get('macos_condition'),
        }
        for r in all_rows
        if r.get('macos_capacity_pct') is not None
    ]
    daily_raw = [
        {'day': r['day'], 'capacity_pct': r['max_capacity_pct']}
        for r in rows
    ]

    design_cycles = latest.get('design_cycle_count')
    if design_cycles is None:
        for r in reversed(all_rows):
            if r.get('design_cycle_count') is not None:
                design_cycles = r['design_cycle_count']
                break

    pred = queries.health_prediction(conn)
    status = pred['status']
    if status == 'insufficient_data':
        reason = 'A forecast needs 30 daily readings over 60 calendar days and 8 weeks.'
    elif status == 'unstable_trend':
        if abs(pred.get('slope_pct_per_day', 0)) > queries.MAX_PREDICTION_SLOPE_PCT_PER_DAY:
            reason = 'The observed slope is too steep to extrapolate safely. Calibration changes and wear can both affect raw capacity.'
        else:
            reason = 'Capacity readings vary too much for a reliable long-term extrapolation.'
    else:
        reason = 'Weekly median trend passes the quality gate. It is an observation, not a battery lifetime guarantee.'

    cur = median(recent) if len(recent) >= 4 else None
    prev = median(prior) if len(prior) >= 4 else None
    cells = latest.get('cell_voltage_mv') or None
    lifetime = {key: latest.get(key) for key in LIFETIME_FIELDS}
    live_native = system_health.read_health(now_ts)
    if live_native.get('macos_capacity_pct') is None and native_history:
        live_native['macos_capacity_pct'] = native_history[-1]['macos_capacity_pct']
        live_native['macos_condition'] = native_history[-1].get('macos_condition')

    return dict(
        **live_native,
        battery_id=active_bid,
        battery_series_count=len(distinct_bids) if full_table else 0,
        design_cycle_count=design_cycles,
        os_markers=os_markers,
        native_history=native_history,
        daily_raw=daily_raw,
        cells=dict(voltages_mv=cells, spread_mv=max(cells) - min(cells) if cells else None),
        lifetime=lifetime if any(v is not None for v in lifetime.values()) else None,
        current_raw_pct=latest.get('max_capacity_pct'),
        median_7d_pct=cur,
        previous_7d_pct=prev,
        change_pp=cur - prev if cur is not None and prev is not None else None,
        points=len(rows),
        span_days=pred.get('span_days', 0),
        cycle_count=latest.get('cycle_count'),
        weekly=[dict(day=d, capacity_pct=median(v)) for d, v in weekly.items()],
        cycle_history=[dict(day=r['day'], cycle_count=r['cycle_count']) for r in all_rows if r['cycle_count'] is not None],
        forecast_status=status,
        forecast_reason=reason,
        latest_ts=latest.get('ts'),
        recent_points=len(recent),
        previous_points=len(prior),
        diagnostics=health_diagnostics.diagnostics(conn, today, battery_id=active_bid if full_table else None),
    )


def overview(conn, now_ts, days=7):
    end = now_ts - now_ts % 3600
    start = end - days * 86400
    current = period_summary(conn, start, end)
    previous = period_summary(conn, start - days * 86400, start)
    power_change = _change(current['battery_only_watts'], previous['battery_only_watts'])
    return dict(
        days=days,
        as_of_ts=end,
        current=current,
        previous=previous,
        comparison=dict(
            status='ok' if power_change is not None else 'insufficient_data',
            power_change_pct=power_change,
            energy_change_pct=_change(current['wh_out'], previous['wh_out']),
            observed_hours_change_pct=_change(current['observed_h'], previous['observed_h']),
        ),
        health=health_summary(conn, now_ts),
    )


def _percentile(values, p):
    values = sorted(values)
    pos = (len(values) - 1) * p
    lo = int(pos)
    hi = min(lo + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (pos - lo)


def runtime_estimate(conn, now_ts, reserve_pct=20):
    if reserve_pct not in (10, 20, 30):
        raise ValueError('reserve must be 10, 20 or 30 percent')
    out = dict(status='unavailable', reserve_pct=reserve_pct, minutes_low=None,
               minutes_median=None, minutes_high=None, window_minutes=0,
               sample_count=0, median_watts=None)
    last = queries.latest_sample(conn)
    if last is None:
        return out
    if now_ts - last['ts'] > 180:
        return dict(out, status='stale')
    if last['on_ac']:
        return dict(out, status='on_ac')
    if last['soc_pct'] <= reserve_pct:
        return dict(out, status='at_reserve')
    h = queries.health_now(conn) or {}
    remaining = h.get('raw_current_capacity_mah')
    if not remaining or not h.get('ts') or abs(h['ts'] - last['ts']) > 90:
        return out
    rows = conn.execute(
        'SELECT ts, current_ma, watts, on_ac FROM battery_samples '
        'WHERE ts >= ? AND ts <= ? ORDER BY ts DESC',
        (last['ts'] - 900, last['ts'])).fetchall()
    block = []
    prev_ts = last['ts']
    for ts, ma, watts, on_ac in rows:
        if prev_ts - ts > 90 or on_ac or ma is None or ma >= -10 or watts is None or watts >= 0:
            break
        block.append((ts, -ma, -watts))
        prev_ts = ts
    out['sample_count'] = len(block)
    out['window_minutes'] = (block[0][0] - block[-1][0]) / 60 if block else 0
    if len(block) < 12 or out['window_minutes'] < 5:
        return dict(out, status='warming_up')
    # Tie the reserve to displayed SoC to avoid mixing raw/current scales.
    available = remaining * (1 - reserve_pct / last['soc_pct'])
    currents = [r[1] for r in block]
    out.update(status='ok',
               minutes_low=round(available / _percentile(currents, .8) * 60),
               minutes_median=round(available / median(currents) * 60),
               minutes_high=round(available / _percentile(currents, .2) * 60),
               median_watts=median(r[2] for r in block))
    return out


def power_events(conn, start, end):
    """Observed state transitions only; gaps and restarts are not plug events."""
    rows = conn.execute(
        'SELECT kind,started,ended FROM sessions WHERE started < ? ORDER BY started,id',
        (end,)).fetchall()
    events = []
    for previous, current in zip(rows, rows[1:]):
        kind, ts, _ = current
        old_kind, _, old_end = previous
        if (start <= ts < end and old_end is not None and 0 <= ts - old_end <= 90
                and old_kind != kind):
            events.append(dict(ts=ts, kind=kind))
    return events


def report_apps(conn, start, end):
    """Same completed-hour boundary as the energy report."""
    return [dict(app=a, attributed_wh=m / 1000)
            for a, m in conn.execute(
                'SELECT app,SUM(attributed_mwh) FROM rollup_hourly_apps '
                f'WHERE hour >= ? AND hour < ? AND app NOT IN ({queries._SYS_PH}) '
                'GROUP BY app ORDER BY SUM(attributed_mwh) DESC LIMIT 10',
                (start, end) + queries.SYSTEM_APPS)]


def report_context(conn, start, end):
    counts = dict(conn.execute(
        'SELECT kind,COUNT(*) FROM sessions WHERE started>=? AND started<? GROUP BY kind',
        (start, end)))
    temp = conn.execute(
        'SELECT SUM(avg_temp_c*(on_battery_sec+on_ac_sec)), '
        'SUM(on_battery_sec+on_ac_sec) FROM rollup_hourly_battery '
        'WHERE hour>=? AND hour<? AND avg_temp_c IS NOT NULL', (start, end)).fetchone()
    return dict(sessions_battery=counts.get('battery', 0),
                sessions_charging=counts.get('charging', 0) + counts.get('full', 0),
                deep_discharges=queries.low_charge_episodes(conn, start, end),
                anomaly_count=conn.execute('SELECT COUNT(*) FROM anomalies WHERE ts>=? AND ts<?',
                                           (start, end)).fetchone()[0],
                avg_temp_c=temp[0] / temp[1] if temp[1] else None)
