"""Durable charger sessions. Only adjacent observations contribute energy/time."""
from __future__ import annotations

import json

from batmond.intervals import positive_average

STRATA_MAX_GAP = 45
SESSION_MAX_GAP = 90
MAX_GAP = SESSION_MAX_GAP

DDL = '''
CREATE TABLE IF NOT EXISTS charger_sessions(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 started INTEGER NOT NULL, last_ts INTEGER NOT NULL, ended INTEGER,
 end_reason TEXT, source_key TEXT NOT NULL, descriptor_json TEXT NOT NULL,
 soc_start REAL, soc_end REAL, metrics_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS charger_sessions_last ON charger_sessions(last_ts);
CREATE TABLE IF NOT EXISTS charger_readings(
 ts INTEGER PRIMARY KEY, session_id INTEGER, data_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS charger_minutes(
 session_id INTEGER NOT NULL, minute INTEGER NOT NULL, data_json TEXT NOT NULL,
 PRIMARY KEY(session_id,minute)
);
CREATE INDEX IF NOT EXISTS charger_minutes_time ON charger_minutes(minute);
'''

_TRANSIENT_OBS_KEYS = (
    'input_w', 'input_v', 'input_a', 'system_load_w',
    'thermally_limited_raw', 'detach_count_total', 'display_context',
)


def initial_metrics():
    return dict(
        observed_sec=0, battery_sec=0, input_sec=0, temp_sec=0,
        charge_sec=0, charge_power_sec=0, charge_ws=0,
        deficit_sec=0, hold_sec=0, battery_in_ws=0, battery_out_ws=0,
        input_ws=0, temp_csec=0, temp_max=None, strata={},
        load_sec=0, load_ws=0, load_bins={},
        renegotiation_count=0, thermally_limited_sec=0,
        ext_display_sec=0, clamshell_sec=0, display_names=[],
    )


def _mean(a, b, key):
    x, y = a.get(key), b.get(key)
    return (x + y) / 2 if x is not None and y is not None else None


def _effective_load(d):
    sl = d.get('system_load_w')
    if sl is not None and sl >= 0:
        return float(sl)
    inp, bat = d.get('input_w'), d.get('watts')
    if inp is not None and bat is not None and inp - bat >= 0:
        return float(inp - bat)
    return None


def condition(d):
    """Conservative comparison bins, not thermal or hardware fault thresholds."""
    soc, temp, battery, power = (d.get(k) for k in ('soc', 'temp', 'watts', 'input_w'))
    if not d.get('charging') or d.get('policy_hold') or any(x is None for x in (soc, temp, battery, power)):
        return None
    if not (20 <= soc < 70 and 20 <= temp < 38 and battery > 0):
        return None
    load = power - battery
    if load < 0:
        return None
    return '{}:{}:{}'.format(int((soc - 20) // 10), int((temp - 20) // 2), int(load // 5))


def accumulate(m, prev, cur, dt, include_strata=True):
    m['observed_sec'] = m.get('observed_sec', 0) + dt
    watts, power, temp = (_mean(prev, cur, k) for k in ('watts', 'input_w', 'temp'))
    if watts is not None:
        m['battery_sec'] = m.get('battery_sec', 0) + dt
        # Integrate positive/negative endpoint contributions linearly across zero crossings.
        m['battery_in_ws'] = m.get('battery_in_ws', 0) + positive_average(float(prev['watts']), float(cur['watts'])) * dt
        m['battery_out_ws'] = m.get('battery_out_ws', 0) + positive_average(float(-prev['watts']), float(-cur['watts'])) * dt
    if power is not None:
        m['input_sec'] = m.get('input_sec', 0) + dt
        m['input_ws'] = m.get('input_ws', 0) + power * dt
    load_a, load_b = _effective_load(prev), _effective_load(cur)
    if load_a is not None and load_b is not None:
        load_mean = (load_a + load_b) / 2.0
        m['load_sec'] = m.get('load_sec', 0) + dt
        m['load_ws'] = m.get('load_ws', 0) + load_mean * dt
        bins = m.setdefault('load_bins', {})
        bkey = str(int(load_mean // 2) * 2)
        bins[bkey] = bins.get(bkey, 0) + dt
    if temp is not None:
        m['temp_sec'] = m.get('temp_sec', 0) + dt
        m['temp_csec'] = m.get('temp_csec', 0) + temp * dt
        m['temp_max'] = max(m['temp_max'] or temp, prev['temp'], cur['temp'])
    if prev['charging'] and cur['charging']:
        m['charge_sec'] = m.get('charge_sec', 0) + dt
        if watts is not None and prev['watts'] > 0 and cur['watts'] > 0:
            m['charge_power_sec'] = m.get('charge_power_sec', 0) + dt
            m['charge_ws'] = m.get('charge_ws', 0) + watts * dt
    if prev['policy_hold'] and cur['policy_hold']:
        m['hold_sec'] = m.get('hold_sec', 0) + dt
    elif watts is not None and prev['watts'] < -5 and cur['watts'] < -5:
        m['deficit_sec'] = m.get('deficit_sec', 0) + dt

    tl_prev, tl_cur = prev.get('thermally_limited_raw'), cur.get('thermally_limited_raw')
    if tl_prev is not None and tl_cur is not None and 0 < tl_cur - tl_prev <= dt + 5:
        m['thermally_limited_sec'] = m.get('thermally_limited_sec', 0) + (tl_cur - tl_prev)

    dc_prev = prev.get('display_context') or {}
    dc_cur = cur.get('display_context') or {}
    if dc_prev.get('external_display') and dc_cur.get('external_display'):
        m['ext_display_sec'] = m.get('ext_display_sec', 0) + dt
    if dc_prev.get('clamshell') and dc_cur.get('clamshell'):
        m['clamshell_sec'] = m.get('clamshell_sec', 0) + dt
    dnames = m.setdefault('display_names', [])
    for name in (dc_cur.get('external_names') or []):
        if isinstance(name, str) and name and name not in dnames and len(dnames) < 4:
            dnames.append(name)

    if include_strata:
        c = condition(prev)
        if c is not None and c == condition(cur):
            bucket = m.setdefault('strata', {}).setdefault(c, dict(sec=0, battery_ws=0, input_ws=0))
            bucket['sec'] += dt
            bucket['battery_ws'] += watts * dt
            bucket['input_ws'] += power * dt


def _is_renegotiation(prev, cur) -> bool:
    if (
        prev.get('detach_count_total') is not None
        and cur.get('detach_count_total') is not None
        and cur['detach_count_total'] == prev['detach_count_total']
        and prev.get('description') == cur.get('description')
        and prev.get('manufacturer') == cur.get('manufacturer')
        and prev.get('identity_kind') == cur.get('identity_kind')
        and (
            prev.get('capability_w') != cur.get('capability_w')
            or prev.get('profile_v') != cur.get('profile_v')
            or prev.get('profile_a') != cur.get('profile_a')
        )
    ):
        return True
    return False


def record(conn, sample, observation, policy):
    """Caller owns the transaction. Persistent last reading makes restarts idempotent."""
    row = conn.execute('SELECT value FROM state WHERE key=?', ('charger_last',)).fetchone()
    prev = json.loads(row[0]) if row else None
    if prev and sample.ts <= prev['ts']:
        return
    level = policy.get('level')
    holding = (
        sample.on_ac
        and policy.get('holding') is True
        and level is not None
        and sample.soc_pct >= level - 3
        and not sample.is_charging
    )
    cur = dict(
        observation,
        ts=sample.ts,
        soc=sample.soc_pct,
        watts=sample.watts,
        temp=sample.temp_c,
        charging=bool(sample.is_charging),
        on_ac=bool(sample.on_ac),
        policy_hold=holding,
        policy_level=level,
        session_id=None,
    )
    sid = prev.get('session_id') if prev else None
    dt = sample.ts - prev['ts'] if prev else 0
    reason = None
    renegotiated = False
    if sid:
        prev_det = prev.get('detach_count_total')
        cur_det = cur.get('detach_count_total')
        detached_between = (
            prev_det is not None and cur_det is not None and cur_det > prev_det
        )
        if dt > SESSION_MAX_GAP:
            reason = 'observation_gap'
        elif not sample.on_ac or detached_between:
            reason = 'disconnected'
        elif prev.get('source_key') != cur.get('source_key'):
            if _is_renegotiation(prev, cur):
                reason = 'profile_renegotiated'
                renegotiated = True
            else:
                reason = 'source_or_profile_changed'
        if reason:
            conn.execute('UPDATE charger_sessions SET ended=last_ts,end_reason=? WHERE id=?', (reason, sid))
            sid = None
    if sample.on_ac:
        if sid is None:
            descriptor = {k: v for k, v in observation.items() if k not in _TRANSIENT_OBS_KEYS}
            init_m = initial_metrics()
            if renegotiated:
                init_m['renegotiation_count'] = 1
            dc = observation.get('display_context') or {}
            for name in (dc.get('external_names') or [])[:4]:
                if isinstance(name, str) and name:
                    init_m['display_names'].append(name)
            sid = conn.execute(
                'INSERT INTO charger_sessions(started,last_ts,source_key,descriptor_json,soc_start,soc_end,metrics_json) VALUES (?,?,?,?,?,?,?)',
                (
                    sample.ts,
                    sample.ts,
                    observation.get('source_key', 'unknown'),
                    json.dumps(descriptor),
                    sample.soc_pct,
                    sample.soc_pct,
                    json.dumps(init_m),
                ),
            ).lastrowid
        elif 0 < dt <= SESSION_MAX_GAP:
            row = conn.execute('SELECT metrics_json FROM charger_sessions WHERE id=?', (sid,)).fetchone()
            m = json.loads(row[0])
            accumulate(m, prev, cur, dt, include_strata=(dt <= STRATA_MAX_GAP))
            conn.execute('UPDATE charger_sessions SET metrics_json=? WHERE id=?', (json.dumps(m), sid))
            minute = sample.ts // 60 * 60
            row = conn.execute('SELECT data_json FROM charger_minutes WHERE session_id=? AND minute=?', (sid, minute)).fetchone()
            point = json.loads(row[0]) if row else initial_metrics()
            accumulate(point, prev, cur, dt, include_strata=(dt <= STRATA_MAX_GAP))
            point.update(soc=sample.soc_pct, ts=sample.ts)
            conn.execute('INSERT OR REPLACE INTO charger_minutes VALUES (?,?,?)', (sid, minute, json.dumps(point)))
        conn.execute('UPDATE charger_sessions SET last_ts=?,soc_end=? WHERE id=?', (sample.ts, sample.soc_pct, sid))
        cur['session_id'] = sid
    conn.execute('INSERT OR REPLACE INTO charger_readings VALUES (?,?,?)', (sample.ts, sid, json.dumps(cur)))
    conn.execute('INSERT OR REPLACE INTO state(key,value) VALUES (?,?)', ('charger_last', json.dumps(cur)))


def prune(conn, now_ts):
    conn.execute('DELETE FROM charger_readings WHERE ts < ?', (now_ts - 48 * 3600,))
    conn.execute('DELETE FROM charger_minutes WHERE minute < ?', (now_ts - 90 * 86400,))


def assessment(conn, now_ts):
    row = conn.execute('SELECT value FROM state WHERE key=?', ('charger_last',)).fetchone()
    if not row:
        return None
    cur = json.loads(row[0])
    code, message = 'observing', 'Collecting a continuous charging window.'
    evidence = dict(observed_sec=0, battery_sec=0, deficit_sec=0)
    if now_ts - cur['ts'] > 90:
        code, message = 'stale', 'Readings are stale. Current source performance is unknown.'
    elif not cur['on_ac']:
        code, message = 'disconnected', 'Running on battery. Connect a source to begin a session.'
    elif cur.get('policy_hold'):
        code, message = 'policy_hold', 'Near the native charge limit; charging is paused. This does not indicate a weak adapter.'
    else:
        rows = conn.execute(
            'SELECT data_json FROM charger_readings WHERE session_id=? AND ts>=? AND ts<=? ORDER BY ts',
            (cur['session_id'], cur['ts'] - 600, cur['ts']),
        ).fetchall()
        points = [json.loads(r[0]) for r in rows]
        m = initial_metrics()
        for a, b in zip(points, points[1:]):
            dt = b['ts'] - a['ts']
            if 0 < dt <= SESSION_MAX_GAP:
                accumulate(m, a, b, dt, include_strata=(dt <= STRATA_MAX_GAP))
        evidence = {k: m[k] for k in ('observed_sec', 'battery_sec', 'deficit_sec')}
        if (
            m['observed_sec'] >= 540
            and m['battery_sec'] >= 540
            and m['deficit_sec'] >= 540
            and cur.get('watts') is not None
            and cur['watts'] < -5
        ):
            code, message = (
                'battery_assisting',
                'Battery supplied power alongside the connected source for at least 9 observed minutes. '
                'Reduce load or compare another charger/cable. A system policy may also cause discharge.',
            )
        elif m['charge_power_sec'] >= 120 and cur['charging'] and cur.get('watts') is not None and cur['watts'] > 0:
            code, message = (
                'charging',
                'Power reaches the battery under the observed load. '
                'This does not certify adapter safety or performance at higher load.',
            )
        elif not cur['charging'] and cur.get('watts') is not None:
            code, message = (
                'paused',
                'Connected, but not charging. Full charge, macOS policy or available power may explain this; no hardware diagnosis.',
            )
    disconnects = conn.execute(
        "SELECT COUNT(*) FROM charger_sessions WHERE end_reason='disconnected' AND ended>=? AND ended<=?",
        (now_ts - 900, now_ts),
    ).fetchone()[0]
    renegotiations = conn.execute(
        "SELECT COUNT(*) FROM charger_sessions WHERE end_reason='profile_renegotiated' AND ended>=? AND ended<=?",
        (now_ts - 900, now_ts),
    ).fetchone()[0]
    return dict(
        cur,
        recent_disconnects=disconnects,
        recent_renegotiations=renegotiations,
        assessment=dict(code=code, message=message, **evidence),
    )
