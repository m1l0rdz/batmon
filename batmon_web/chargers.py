"""Read-only charger evidence, dual verdicts, and condition-matched session comparisons."""
import json
from collections import defaultdict

from batmond.chargers import assessment


def ratio(total, seconds):
    return total / seconds if seconds else None


def _percentile_from_bins(bins_dict, quantile, step=2.0):
    if not isinstance(bins_dict, dict) or not bins_dict:
        return None
    items = sorted((float(k), float(v)) for k, v in bins_dict.items() if v and v > 0)
    total = sum(v for _, v in items)
    if total <= 0:
        return None
    target = total * quantile
    acc = 0.0
    for lo, sec in items:
        if acc + sec >= target:
            frac = (target - acc) / sec if sec > 0 else 0.5
            return lo + step * max(0.0, min(1.0, frac))
        acc += sec
    return items[-1][0] + step * 0.5


def dual_verdicts(summary, descriptor=None, recent_disconnects=0, recent_renegotiations=0):
    desc = descriptor or {}
    cap_w = desc.get('capability_w')
    model = desc.get('model') or {}
    ref_w = model.get('fast_charge_reference_w')
    nom_wh = model.get('nominal_wh')

    obs_sec = summary.get('observed_sec') or 0
    def_sec = summary.get('deficit_sec') or 0
    hold_sec = summary.get('hold_sec') or 0
    chg_p_sec = summary.get('charge_power_sec') or 0
    therm_sec = summary.get('thermally_limited_sec') or 0
    reneg = max(summary.get('renegotiation_count') or 0, recent_renegotiations or 0)
    load_p50 = summary.get('load_p50_w')
    load_p95 = summary.get('load_p95_w')
    headroom_p95 = (cap_w - load_p95) if (cap_w is not None and load_p95 is not None) else None
    bat_out = summary.get('battery_out_wh')

    # Verdict 1: Workload support
    if recent_disconnects >= 2 or reneg >= 3:
        w_code = 'unstable_link'
        w_label = 'Unstable power link'
        w_detail = (
            f'{recent_disconnects} disconnects and {reneg} PD profile drops observed recently. '
            'Check the USB-C cable, monitor hub, or port.'
        )
    elif def_sec >= 540:
        w_code = 'underpowered'
        w_label = 'Underpowered for observed load'
        w_detail = (
            f'Battery assisted the source for {round(def_sec / 60)} min'
            + (f' ({bat_out:.2f} Wh supplied)' if bat_out else '')
            + '. Use a higher-wattage adapter or MagSafe during sustained heavy tasks.'
        )
    elif 60 <= def_sec < 540 and obs_sec >= 600:
        w_code = 'peak_assist'
        w_label = 'Sustains typical load, battery assists on peaks'
        w_detail = (
            f'Handled ordinary load, with brief battery assist ({round(def_sec / 60)} min) during peak demand.'
        )
    elif obs_sec >= 300:
        w_code = 'sustains_load'
        w_label = (
            f'Sustains observed load (+{headroom_p95:.0f} W headroom)'
            if headroom_p95 is not None and headroom_p95 >= 0
            else 'Sustains observed load'
        )
        w_detail = (
            f'Powered the Mac without sustained battery drain over {round(obs_sec / 60)} observed min'
            + (f' (median load {load_p50:.1f} W, p95 {load_p95:.1f} W).' if load_p50 is not None and load_p95 is not None else '.')
        )
    else:
        w_code = 'insufficient_data'
        w_label = 'Insufficient workload observation'
        w_detail = 'Observe at least 5 minutes on external power to evaluate workload support.'

    workload_verdict = dict(
        code=w_code,
        label=w_label,
        detail=w_detail,
        load_p50_w=load_p50,
        load_p95_w=load_p95,
        headroom_p95_w=headroom_p95,
        deficit_sec=def_sec,
        battery_out_wh=bat_out,
    )

    # Verdict 2: Recharge speed
    avg_chg_w = summary.get('avg_charge_w')
    avg_temp = summary.get('avg_temp_c')
    mins_30 = (nom_wh * 0.30 / avg_chg_w * 60.0) if (nom_wh and avg_chg_w and avg_chg_w > 0) else None

    if obs_sec >= 180 and hold_sec >= 0.5 * obs_sec and chg_p_sec < 300:
        s_code = 'held_by_policy'
        s_label = 'Paused by macOS charge limit'
        s_detail = 'Zero battery gain is expected while macOS holds charge near the configured limit.'
    elif therm_sec >= 120 or (chg_p_sec >= 180 and avg_temp is not None and avg_temp >= 38.0):
        s_code = 'thermally_limited'
        s_label = 'Warm / thermally throttled charging'
        s_detail = 'Elevated battery temperature observed while charging; improve airflow or stagger heavy load.'
    elif chg_p_sec >= 300 and avg_chg_w is not None and avg_chg_w > 0:
        fast_floor = (0.6 * ref_w) if ref_w else 35.0
        if avg_chg_w >= fast_floor:
            s_code = 'fast_or_normal'
            s_label = f'Fast / full rate (+{avg_chg_w:.1f} W)'
        else:
            s_code = 'moderate'
            s_label = f'Moderate top-up (+{avg_chg_w:.1f} W)'
        s_detail = (
            f'Averaged +{avg_chg_w:.1f} W into the battery over {round(chg_p_sec / 60)} charging min'
            + (f' (~{round(mins_30)} min per +30% SoC).' if mins_30 is not None else '.')
        )
    else:
        s_code = 'insufficient_data'
        s_label = 'Insufficient charging window'
        s_detail = 'Needs at least 5 minutes of active charging below full/hold state to rate refill speed.'

    speed_verdict = dict(
        code=s_code,
        label=s_label,
        detail=s_detail,
        avg_charge_w=avg_chg_w,
        minutes_per_30pct=mins_30,
    )
    return workload_verdict, speed_verdict


def summarize(m):
    load_sec = m.get('load_sec', 0)
    load_bins = m.get('load_bins') or {}
    chg_p_sec = m.get('charge_power_sec', 0)
    return dict(
        observed_sec=m['observed_sec'],
        power_observed_sec=m['battery_sec'],
        input_observed_sec=m['input_sec'],
        temp_observed_sec=m['temp_sec'],
        charge_sec=m['charge_sec'],
        charge_power_sec=chg_p_sec,
        hold_sec=m['hold_sec'],
        deficit_sec=m['deficit_sec'],
        battery_in_wh=m['battery_in_ws'] / 3600 if m['battery_sec'] else None,
        battery_out_wh=m['battery_out_ws'] / 3600 if m['battery_sec'] else None,
        avg_battery_w=ratio(m['battery_in_ws'] - m['battery_out_ws'], m['battery_sec']),
        avg_charge_w=ratio(m['charge_ws'], chg_p_sec),
        avg_input_w=ratio(m['input_ws'], m['input_sec']),
        avg_load_w=ratio(m.get('load_ws', 0), load_sec),
        load_p50_w=_percentile_from_bins(load_bins, 0.50),
        load_p95_w=_percentile_from_bins(load_bins, 0.95),
        avg_temp_c=ratio(m['temp_csec'], m['temp_sec']),
        max_temp_c=m['temp_max'],
        renegotiation_count=m.get('renegotiation_count', 0),
        thermally_limited_sec=m.get('thermally_limited_sec', 0),
        ext_display_sec=m.get('ext_display_sec', 0),
        clamshell_sec=m.get('clamshell_sec', 0),
        display_names=list(m.get('display_names') or []),
        comparable_sec=sum(b['sec'] for b in m.get('strata', {}).values()),
    )


def _session(row):
    sid, start, last, end, reason, key, desc_raw, soc_start, soc_end, metrics = row
    m = json.loads(metrics)
    desc = json.loads(desc_raw)
    summ = summarize(m)
    wv, sv = dual_verdicts(summ, desc)
    return dict(
        id=sid,
        started=start,
        last_ts=last,
        ended=end,
        end_reason=reason,
        source_key=key,
        descriptor=desc,
        soc_start=soc_start,
        soc_end=soc_end,
        coverage_pct=100 * m['observed_sec'] / (last - start) if last > start else None,
        workload_verdict=wv,
        speed_verdict=sv,
        **summ,
    )


def session(conn, sid):
    row = conn.execute('SELECT * FROM charger_sessions WHERE id=?', (sid,)).fetchone()
    if row is None:
        return None
    result = _session(row)
    points = conn.execute(
        'SELECT minute,data_json FROM charger_minutes WHERE session_id=? ORDER BY minute DESC LIMIT 1441',
        (sid,),
    ).fetchall()
    result['points_truncated'] = len(points) > 1440
    points = list(reversed(points[:1440]))
    result['points'] = [dict(minute=minute, soc=(m := json.loads(raw))['soc'], **summarize(m)) for minute, raw in points]
    return result


def _merge_pattern_summary(items):
    merged_bins = defaultdict(float)
    display_names = []
    charge_ws = 0.0
    charge_p_sec = 0.0
    temp_csec = 0.0
    temp_sec = 0.0
    for s in items:
        if s.get('avg_charge_w') is not None and s.get('charge_power_sec'):
            charge_ws += s['avg_charge_w'] * s['charge_power_sec']
            charge_p_sec += s['charge_power_sec']
        if s.get('avg_temp_c') is not None and s.get('temp_observed_sec'):
            temp_csec += s['avg_temp_c'] * s['temp_observed_sec']
            temp_sec += s['temp_observed_sec']
        for name in s.get('display_names') or []:
            if name not in display_names and len(display_names) < 4:
                display_names.append(name)
    p50_vals = [s['load_p50_w'] for s in items if s.get('load_p50_w') is not None]
    p95_vals = [s['load_p95_w'] for s in items if s.get('load_p95_w') is not None]
    bat_out_vals = [s['battery_out_wh'] for s in items if s.get('battery_out_wh') is not None]
    return dict(
        observed_sec=sum(s['observed_sec'] for s in items),
        charge_sec=sum(s['charge_sec'] for s in items),
        charge_power_sec=charge_p_sec,
        hold_sec=sum(s['hold_sec'] for s in items),
        deficit_sec=sum(s['deficit_sec'] for s in items),
        power_observed_sec=sum(s['power_observed_sec'] for s in items),
        battery_in_wh=sum(s['battery_in_wh'] or 0 for s in items) if any(s['battery_in_wh'] is not None for s in items) else None,
        battery_out_wh=sum(bat_out_vals) if bat_out_vals else None,
        avg_charge_w=(charge_ws / charge_p_sec) if charge_p_sec > 0 else None,
        avg_temp_c=(temp_csec / temp_sec) if temp_sec > 0 else None,
        load_p50_w=(sum(p50_vals) / len(p50_vals)) if p50_vals else None,
        load_p95_w=max(p95_vals) if p95_vals else None,
        renegotiation_count=sum(s.get('renegotiation_count', 0) for s in items),
        thermally_limited_sec=sum(s.get('thermally_limited_sec', 0) for s in items),
        ext_display_sec=sum(s.get('ext_display_sec', 0) for s in items),
        clamshell_sec=sum(s.get('clamshell_sec', 0) for s in items),
        display_names=display_names,
    )


def overview(conn, now_ts, days=30):
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='charger_sessions'").fetchone()
    if not exists:
        return dict(current=None, sessions=[], patterns=[], available=False, days=days, total_sessions=0, truncated=False)
    rows = conn.execute(
        'SELECT * FROM charger_sessions WHERE last_ts>=? AND started<=? ORDER BY started DESC LIMIT 501',
        (now_ts - days * 86400, now_ts),
    ).fetchall()
    total = conn.execute(
        'SELECT COUNT(*) FROM charger_sessions WHERE last_ts>=? AND started<=?',
        (now_ts - days * 86400, now_ts),
    ).fetchone()[0]
    sessions = [_session(r) for r in rows[:500]]
    groups = defaultdict(list)
    for s in sessions:
        groups[s['source_key']].append(s)
    patterns = []
    for key, items in groups.items():
        agg = _merge_pattern_summary(items)
        wv, sv = dual_verdicts(agg, items[0]['descriptor'])
        patterns.append(dict(
            source_key=key,
            descriptor=items[0]['descriptor'],
            identity_kind=items[0]['descriptor'].get('identity_kind', 'descriptor'),
            sessions=len(items),
            deficit_sessions=sum(s['deficit_sec'] >= 540 for s in items),
            workload_verdict=wv,
            speed_verdict=sv,
            **agg,
        ))
    cur = assessment(conn, now_ts)
    if cur is not None:
        active_sess = next((s for s in sessions if s['id'] == cur.get('session_id')), None)
        if active_sess is not None and cur.get('on_ac'):
            wv, sv = dual_verdicts(
                active_sess,
                active_sess['descriptor'],
                recent_disconnects=cur.get('recent_disconnects', 0),
                recent_renegotiations=cur.get('recent_renegotiations', 0),
            )
            cur['workload_verdict'] = wv
            cur['speed_verdict'] = sv
        else:
            cur['workload_verdict'] = None
            cur['speed_verdict'] = None
    return dict(
        current=cur,
        sessions=sessions,
        patterns=patterns,
        available=True,
        days=days,
        total_sessions=total,
        truncated=total > 500,
    )


def compare(conn, a, b):
    base = dict(status='withheld', matched_sec=0, a_w=None, b_w=None, delta_w=None,
                a_id=a, b_id=b, strata=[])
    if a == b:
        return dict(base, reason='Choose two different sessions.')
    values = []
    for sid in (a, b):
        row = conn.execute('SELECT metrics_json FROM charger_sessions WHERE id=?', (sid,)).fetchone()
        if row is None:
            return dict(base, reason='A selected session is unavailable.')
        m = json.loads(row[0])
        values.append(m)
    ma, mb = values
    # Same context distribution on both sides; weight by overlapping duration.
    weight = aw = bw = 0
    buckets = []
    for key in sorted(ma.get('strata', {}).keys() & mb.get('strata', {}).keys()):
        x, y = ma['strata'][key], mb['strata'][key]
        seconds = min(x['sec'], y['sec'])
        weight += seconds
        ax, by = x['battery_ws'] / x['sec'], y['battery_ws'] / y['sec']
        aw += ax * seconds
        bw += by * seconds
        buckets.append(dict(condition=key, matched_sec=seconds, a_w=ax, b_w=by))
    base.update(
        matched_sec=weight,
        strata=buckets,
        a_eligible_sec=sum(s['sec'] for s in ma.get('strata', {}).values()),
        b_eligible_sec=sum(s['sec'] for s in mb.get('strata', {}).values()),
    )
    if weight < 300:
        return dict(
            base,
            reason='Need at least 5 minutes of shared conditions: charging at 20-70% SOC, 20-38 C battery temperature, '
                   'and the same estimated system-load band. Missing input power or temperature excludes an interval.',
        )
    return dict(
        base,
        status='comparable',
        a_w=aw / weight,
        b_w=bw / weight,
        delta_w=(bw - aw) / weight,
        reason='Battery charging power, weighted to the same observed conditions. '
               'An observational comparison, not a controlled benchmark or a safety rating.',
    )
