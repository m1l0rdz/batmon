"""Evidence-based battery care guidance ("what not to do") and legacy habit heuristic.

Every Care Card pairs observed evidence + denominator with a clear "what not to do"
explanation, one concrete action, and a measurable metric for 7-day follow-up tracking.
"""
from batmond.anomalies import SYSTEM_DAEMONS

CHARGING_SOURCE = 'https://support.apple.com/en-us/102338'
ENERGY_SOURCE = 'https://support.apple.com/guide/activity-monitor/actmntr43697/mac'
CARE_SOURCE = 'https://www.apple.com/batteries/maximizing-performance/'
CYCLES_SOURCE = 'https://www.apple.com/batteries/why-lithium-ion/'
HEALTH_SOURCE = 'https://support.apple.com/en-us/102589'
ADAPTER_SOURCE = 'https://support.apple.com/en-us/109509'


def _clamp01(x):
    return max(0.0, min(1.0, x))


def compute_score(habits, health_history):
    """Retained for /api/advisor backward compatibility; hidden from primary Report and Menu."""
    parts = []
    observed = habits.get('observed_h', 0)
    fp = habits.get('full_pct_of_ac')
    if fp is not None:
        parts.append(dict(
            name='High-charge exposure',
            points=round(_clamp01(1 - fp / 50) * 60, 1),
            max=60,
            why='%.1f%% of observed AC segment time held at >=95%% (endpoint estimate)' % fp,
        ))
    deep = habits.get('deep_discharges')
    if deep is not None and observed > 0:
        parts.append(dict(
            name='Low-charge episodes',
            points=round(_clamp01(1 - deep / 5) * 40, 1),
            max=40,
            why='%d observed episodes below 10%% in 30 days; re-armed at 20%%' % deep,
        ))
    available = sum(p['max'] for p in parts)
    result = dict(
        score=None, grade=None, components=parts,
        available_weight=available, observed_h=observed, score_kind='habits',
    )
    if observed < 24 or not available:
        return result
    score = round(sum(p['points'] for p in parts) / available * 100)
    grade = 'excellent' if score >= 90 else 'good' if score >= 75 else 'fair' if score >= 50 else 'poor'
    return dict(result, score=score, grade=grade)


def care_cards(ctx):
    h = ctx.get('habits') or {}
    protecting = (ctx.get('charge_limit') or {}).get('holding') is True
    observed_h = h.get('observed_h') or 0.0
    cards = []

    def add(
        key, severity, title, body, avoid_rule, action, target, source,
        metric_key, metric_value, metric_unit, denominator_h=None,
    ):
        cards.append(dict(
            id=key,
            severity=severity,
            title=title,
            body=body,
            avoid_rule=avoid_rule,
            action=action,
            target_tab=target,
            source_url=source,
            metric_key=metric_key,
            metric_value=metric_value,
            metric_unit=metric_unit,
            denominator_h=observed_h if denominator_h is None else denominator_h,
        ))

    # 1. Warm high-SoC co-exposure (calendar aging primary driver)
    warm_h = h.get('high_soc_warm_h')
    if warm_h is not None and warm_h >= 4.0 and observed_h >= 12.0:
        clam_note = (
            ' Closed-clamshell use accounted for %.1f h on AC.' % h['clamshell_ac_h']
            if (h.get('clamshell_ac_h') or 0) >= 2.0 else ''
        )
        add(
            'high_soc_warm_ac',
            'high' if warm_h >= 10.0 and not protecting else 'medium',
            'Reduce warm time near full charge on AC',
            '%.1f h were spent on AC with charge >=80%% and battery temperature >=35 C over %.1f observed hours.%s'
            % (warm_h, observed_h, clam_note),
            'Do not leave the MacBook parked near 100% on external power while running hot or with restricted airflow (such as closed clamshell on a warm desk). Calendar aging accelerates when high state of charge and heat overlap.',
            'Enable Optimized Battery Charging or an 80% Charge Limit in Battery Settings and improve desk airflow during sustained builds.',
            'charging',
            CHARGING_SOURCE,
            'high_soc_warm_h',
            round(warm_h, 2),
            'h',
        )

    # 2. Prolonged >=95% AC hold (endpoint or v2 exposure)
    fp = h.get('full_pct_of_ac')
    if fp is not None and fp > 30:
        if protecting:
            add(
                'charge_limit_recovery',
                'low',
                'A charge limit is enabled',
                'Historical high-charge exposure is %.1f%% of observed AC segment time. This is an endpoint estimate; your current charge-limit policy is enabled.' % fp,
                'Do not disable the limit for ordinary desk days unless you need maximum unplugged runtime; occasional 100% calibration charges by macOS are normal.',
                'Keep the limit if it suits your daily runtime; review the actual value in Battery settings.',
                'charging',
                CHARGING_SOURCE,
                'full_pct_of_ac',
                round(fp, 1),
                '% of AC time',
            )
        else:
            add(
                'parked_at_full',
                'medium',
                'Reduce prolonged high charge',
                'About %.1f%% of observed AC segment time was held at >=95%%. Nighttime charging alone is not a problem.' % fp,
                'Do not keep a mostly-docked MacBook continuously held at 95-100% for weeks when unplugged mobility is rarely needed.',
                'Use Optimized Battery Charging or a charge limit in Battery settings when usually plugged in.',
                'charging',
                CHARGING_SOURCE,
                'full_pct_of_ac',
                round(fp, 1),
                '% of AC time',
            )

    # 3. Hot charging under heavy load
    hot_h = h.get('hot_charge_h')
    if hot_h is not None and hot_h >= 0.5:
        add(
            'hot_charging_load',
            'high' if hot_h >= 2.0 else 'medium',
            'Avoid fast charging while battery temperature is >=38 C',
            '%.1f h of active charging occurred with the battery sensor at or above 38 C.' % hot_h,
            'Do not combine fast charging from low SoC with sustained heavy CPU/GPU workloads on soft, heat-trapping surfaces (bed, couch, pillow, or sleeve).',
            'Charge on a hard ventilated surface, or let heavy tasks finish before rapid top-ups.',
            'charging',
            CARE_SOURCE,
            'hot_charge_h',
            round(hot_h, 2),
            'h',
        )

    # 4. Underpowered monitor / hub battery-assist micro-cycling
    patterns = ctx.get('charger_patterns') or []
    weak_setups = [p for p in patterns if (p.get('deficit_sessions') or 0) >= 3]
    if weak_setups:
        worst = max(weak_setups, key=lambda p: p.get('deficit_sessions', 0))
        desc = (worst.get('descriptor') or {}).get('description') or 'Connected adapter/hub'
        cap = (worst.get('descriptor') or {}).get('capability_w')
        cap_txt = f' ({cap:.0f} W)' if cap else ''
        n_sess = worst.get('deficit_sessions', 0)
        add(
            'underpowered_ac_cycling',
            'medium',
            'Avoid repeated battery-assist drain on an underpowered hub or monitor',
            f'{desc}{cap_txt} required battery assistance (>=9 min below -5 W) in {n_sess} sessions.',
            'Do not run sustained high-wattage builds or GPU loads solely through an underpowered USB-C hub or monitor pass-through, which causes repeated shallow discharge/recharge cycles on AC.',
            'Use MagSafe or a higher-wattage USB-C PD port for heavy workloads; keep the lower-wattage monitor cable for ordinary desk work.',
            'charging',
            ADAPTER_SOURCE,
            'deficit_sessions',
            n_sess,
            'sessions',
        )

    # 5. Frequent deep discharges (<10%)
    deep = h.get('deep_discharges') or 0
    if deep >= 3:
        add(
            'deep_discharges',
            'medium',
            'Plan a charging reserve',
            '%d low-charge episodes were observed in 30 days. Sleep fragments below 10%% count as one episode until charge reaches 20%%.' % deep,
            'Do not intentionally drain a lithium-ion MacBook battery to 0% to "calibrate" it, and never store an empty MacBook uncharged (for multi-month storage, power down around 50% in a cool place).',
            'For a practical runtime buffer, connect power around 20% when convenient. No deliberate full discharge is needed.',
            'charging',
            CARE_SOURCE,
            'deep_discharges',
            deep,
            'episodes',
        )

    # 6. Unnecessary manual desk cycling
    manual_cyc = h.get('manual_desk_cycles_14d') or 0
    if (h.get('ac_share_pct') or 0) >= 65 and not protecting and manual_cyc >= 4:
        add(
            'manual_desk_cycling',
            'low',
            'Avoid manual unplug-and-drain cycles at your desk',
            '%d deep unplug-to-low-charge runs occurred in 14 days despite %.0f%% desk AC availability.' % (manual_cyc, h['ac_share_pct']),
            'Do not unplug your MacBook at a desk every day just to "exercise" the battery - avoidable deep cycles add wear that AC pass-through with a charge limit avoids.',
            'Stay connected on AC at your desk and enable Optimized Battery Charging or an 80% Charge Limit.',
            'charging',
            CYCLES_SOURCE,
            'manual_desk_cycles_14d',
            manual_cyc,
            'cycles',
        )
    elif (h.get('ac_share_pct') or 0) > 95 and not protecting:
        add(
            'mostly_docked',
            'low',
            'Mostly used on external power',
            'External power accounts for %.0f%% of recorded time. There is no need to cycle the battery just to use it.' % h['ac_share_pct'],
            'Do not manually cycle the battery when docked; instead avoid holding 100% continuously without charging management.',
            'Review optimized charging and the charge limit in Battery settings.',
            'charging',
            CHARGING_SOURCE,
            'ac_share_pct',
            round(h['ac_share_pct'], 1),
            '%',
        )

    # 7. Elevated standby sleep drain across confirmed battery sleep windows
    standby = ctx.get('standby') or {}
    if (standby.get('window_count') or 0) >= 2 and (standby.get('median_pct_per_h') or 0) > 0.35:
        rate = standby['median_pct_per_h']
        add(
            'elevated_sleep_drain',
            'medium',
            'Reduce elevated standby drain during sleep',
            'Median battery sleep drain is %.2f%%/h across %d confirmed sleep windows (typical Apple Silicon standby is ~0.05-0.25%%/h).' % (rate, standby['window_count']),
            'Do not leave bus-powered USB hubs, external SSDs, or runaway wake assertions connected when putting the MacBook to sleep in a bag.',
            'Disconnect external USB-C accessories before sleep and inspect Sleep & Gaps in Usage.',
            'usage',
            ENERGY_SOURCE,
            'sleep_pct_per_h',
            round(rate, 2),
            '%/h',
        )

    # 8. Raw capacity step context
    health = ctx.get('health') or {}
    change_pp = health.get('change_pp')
    if change_pp is not None and change_pp <= -2.0:
        os_note = (
            ' A recent macOS build update (%s) was recorded and often triggers fuel-gauge recalibration.'
            % health['os_markers'][-1]['os_build']
            if health.get('os_markers') else ''
        )
        add(
            'capacity_step_context',
            'low',
            'Interpret raw capacity dips alongside macOS Battery Health',
            '7-day raw sensor median moved %.1f pp compared with the prior week.%s' % (change_pp, os_note),
            'Do not run forced 100%-to-0% "recalibration" loops in response to a single raw-sensor dip; raw mAh estimates fluctuate with temperature, charge limits, and OS updates.',
            'Compare the official macOS Maximum Capacity and Condition in Health over the next 2-4 weeks.',
            'health',
            HEALTH_SOURCE,
            'raw_change_pp',
            round(change_pp, 2),
            'pp',
        )

    # 9. Leading chip-energy process
    top = ctx.get('top_apps') or []
    if top and (top[0].get('share_pct') or 0) > 40:
        a = top[0]
        name = a['app']
        system = (
            name in SYSTEM_DAEMONS
            or name in {'WindowServer', 'SystemUIServer', 'kernel_task'}
            or (name.islower() and ' ' not in name and name.endswith('d'))
        )
        add(
            'heavy_app',
            'medium',
            'Review the leading chip-energy estimate',
            '%s accounts for %.0f%% of the displayed chip-energy allocation (%.1f Wh, 24h, AC and battery combined). This is not measured whole-Mac energy.'
            % (a['app'], a['share_pct'], a['attributed_wh']),
            'Do not force-kill macOS system daemons (which respawn and can corrupt sync state).' if system else
            'Do not leave idle background tabs, containers, or watchers polling continuously while on battery.',
            'Compare Activity Monitor and the current workload. Do not stop system services.' if system else
            'Save your work, reduce optional background tasks, then compare power under a similar workload.',
            'apps',
            ENERGY_SOURCE,
            'top_app_share_pct',
            round(a['share_pct'], 1),
            '%',
            denominator_h=24.0,
        )

    culprit = ctx.get('frequent_culprit')
    if culprit:
        add(
            'sleep_culprit',
            'medium',
            'Review activity during sleep gaps',
            '%s appeared in %d abnormal sleep-gap records. Co-occurrence is evidence to investigate, not proof of the energy cause.'
            % (culprit['proc'], culprit['n']),
            'Do not ignore repeated >=5% overnight battery drops when a background app or peripheral prevents deep sleep.',
            'Check background activity and connected peripherals before the next sleep interval.',
            'anomalies',
            ENERGY_SOURCE,
            'sleep_culprit_count',
            culprit['n'],
            'events',
        )

    br = ctx.get('avg_brightness_7d')
    if br is not None and br > 80:
        add(
            'high_brightness',
            'low',
            'Try a lower display brightness',
            'Mean recorded brightness is %.0f%% over 7 days. Brightness is a setting, not a measurement of display watts.' % br,
            'Do not run maximum HDR/100% panel brightness on battery when indoor ambient light does not require it.',
            'Lower brightness to a comfortable level and compare battery draw during the same task.',
            'energy',
            CARE_SOURCE,
            'avg_brightness_7d',
            round(br, 0),
            '%',
            denominator_h=168.0,
        )

    cards.sort(key=lambda r: ('high', 'medium', 'low').index(r['severity']))
    return cards


def recommendations(ctx):
    return care_cards(ctx)
