"""Shared interval integration, boundary clipping, exposure bucketing, and gap detection.

Used by both batmond (Python 3.9+ LaunchDaemon) and batmon_web (read-only API).
Adjacent samples contribute time and energy only when 0 < dt <= MAX_GAP_SEC and
both endpoints share the same external-power state (on_ac).
"""
from __future__ import annotations

import math
from typing import Optional, Sequence

MAX_GAP_SEC = 90
FIELDS = ("watts", "brightness_pct", "soc_pct", "temp_c")


def _finite(value) -> bool:
    return (
        value is not None
        and not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
    )


def positive_average(a: float, b: float) -> float:
    """Mean positive part of a linear signal across an interval, handling zero crossings."""
    if a >= 0.0 and b >= 0.0:
        return (a + b) / 2.0
    if a <= 0.0 and b <= 0.0:
        return 0.0
    pos = max(a, b)
    return (pos * pos) / (2.0 * abs(b - a))


def _ge_fraction_bounds(a: float, b: float, threshold: float) -> Optional[tuple[float, float]]:
    """Sub-interval [u0, u1] in [0, 1] where linear(a, b, u) >= threshold."""
    if a >= threshold and b >= threshold:
        return (0.0, 1.0)
    if a < threshold and b < threshold:
        return None
    if b == a:
        return (0.0, 1.0) if a >= threshold else None
    cross = max(0.0, min(1.0, (threshold - a) / (b - a)))
    return (cross, 1.0) if b > a else (0.0, cross)


def _lt_fraction_bounds(a: float, b: float, threshold: float) -> Optional[tuple[float, float]]:
    """Sub-interval [u0, u1] in [0, 1] where linear(a, b, u) < threshold."""
    if a < threshold and b < threshold:
        return (0.0, 1.0)
    if a >= threshold and b >= threshold:
        return None
    if b == a:
        return (0.0, 1.0) if a < threshold else None
    cross = max(0.0, min(1.0, (threshold - a) / (b - a)))
    return (0.0, cross) if b > a else (cross, 1.0)


def _overlap_len(i1: Optional[tuple[float, float]], i2: Optional[tuple[float, float]]) -> float:
    if i1 is None or i2 is None:
        return 0.0
    lo = max(i1[0], i2[0])
    hi = min(i1[1], i2[1])
    return max(0.0, hi - lo)


def clip_segment(segment: dict, start: float, end: float) -> Optional[dict]:
    lo = max(float(start), float(segment["start"]))
    hi = min(float(end), float(segment["end"]))
    if hi <= lo:
        return None
    result = dict(segment, start=lo, end=hi)
    duration = float(segment["end"] - segment["start"])
    for name in FIELDS:
        a, b = segment[name]
        if _finite(a) and _finite(b):
            fa, fb = float(a), float(b)
            result[name] = (
                fa + (fb - fa) * (lo - segment["start"]) / duration,
                fa + (fb - fa) * (hi - segment["start"]) / duration,
            )
        else:
            result[name] = (None, None)
    return result


def valid_segments(
    rows: Sequence[Sequence],
    start: Optional[float] = None,
    end: Optional[float] = None,
    max_gap: int = MAX_GAP_SEC,
) -> list[dict]:
    """Build clipped same-source segments from ordered sample tuples.

    Expected row layout:
      (ts, on_ac, is_charging, watts, brightness_pct, soc_pct, temp_c[, clamshell, ext_display])
    """
    segments: list[dict] = []
    for a, b in zip(rows, rows[1:]):
        dt = b[0] - a[0]
        if not (0 < dt <= max_gap) or bool(a[1]) != bool(b[1]):
            continue
        seg = {
            "start": float(a[0]),
            "end": float(b[0]),
            "on_ac": bool(a[1]),
            "charging": bool(a[2] and b[2]),
            "clamshell": bool(a[7] and b[7]) if len(a) > 7 and len(b) > 7 and a[7] is not None and b[7] is not None else False,
            "ext_display": bool(a[8] and b[8]) if len(a) > 8 and len(b) > 8 and a[8] is not None and b[8] is not None else False,
        }
        for idx, name in enumerate(FIELDS, 3):
            va = a[idx] if len(a) > idx else None
            vb = b[idx] if len(b) > idx else None
            seg[name] = (float(va) if _finite(va) else None, float(vb) if _finite(vb) else None)
        if start is not None and end is not None:
            clipped = clip_segment(seg, start, end)
            if clipped is not None:
                segments.append(clipped)
        else:
            segments.append(seg)
    return segments


def integrate_segments(segments: Sequence[dict]) -> dict:
    observed_sec = 0.0
    on_battery_sec = 0.0
    on_ac_sec = 0.0
    power_sec = 0.0
    bat_power_sec = 0.0
    temp_sec = 0.0
    bright_sec = 0.0

    ws_in = 0.0
    ws_out = 0.0
    ws_signed = 0.0
    bat_ws_out = 0.0
    temp_csec = 0.0
    max_temp: Optional[float] = None
    bright_psec = 0.0

    ac_soc_lt80_sec = 0.0
    ac_soc_80_95_sec = 0.0
    ac_soc_ge95_sec = 0.0
    bat_soc_lt20_sec = 0.0
    bat_soc_lt10_sec = 0.0
    high_soc_warm_sec = 0.0
    hot_charge_sec = 0.0
    clamshell_ac_sec = 0.0
    ext_display_sec = 0.0

    for seg in segments:
        dt = float(seg["end"] - seg["start"])
        if dt <= 0:
            continue
        observed_sec += dt
        if seg["on_ac"]:
            on_ac_sec += dt
            if seg.get("clamshell"):
                clamshell_ac_sec += dt
        else:
            on_battery_sec += dt
        if seg.get("ext_display"):
            ext_display_sec += dt

        w0, w1 = seg["watts"]
        if w0 is not None and w1 is not None:
            power_sec += dt
            in_avg = positive_average(w0, w1)
            out_avg = positive_average(-w0, -w1)
            ws_in += in_avg * dt
            ws_out += out_avg * dt
            ws_signed += ((w0 + w1) / 2.0) * dt
            if not seg["on_ac"]:
                bat_power_sec += dt
                bat_ws_out += out_avg * dt

        b0, b1 = seg["brightness_pct"]
        if b0 is not None and b1 is not None:
            bright_sec += dt
            bright_psec += ((b0 + b1) / 2.0) * dt

        t0, t1 = seg["temp_c"]
        if t0 is not None and t1 is not None:
            temp_sec += dt
            temp_csec += ((t0 + t1) / 2.0) * dt
            hi_t = max(t0, t1)
            max_temp = hi_t if max_temp is None else max(max_temp, hi_t)
            if seg["charging"]:
                hot_bounds = _ge_fraction_bounds(t0, t1, 38.0)
                if hot_bounds is not None:
                    hot_charge_sec += (hot_bounds[1] - hot_bounds[0]) * dt

        s0, s1 = seg["soc_pct"]
        if s0 is not None and s1 is not None:
            if seg["on_ac"]:
                b_lt80 = _lt_fraction_bounds(s0, s1, 80.0)
                b_ge80 = _ge_fraction_bounds(s0, s1, 80.0)
                b_lt95 = _lt_fraction_bounds(s0, s1, 95.0)
                b_ge95 = _ge_fraction_bounds(s0, s1, 95.0)
                if b_lt80 is not None:
                    ac_soc_lt80_sec += (b_lt80[1] - b_lt80[0]) * dt
                ac_soc_80_95_sec += _overlap_len(b_ge80, b_lt95) * dt
                if b_ge95 is not None:
                    ac_soc_ge95_sec += (b_ge95[1] - b_ge95[0]) * dt
                if t0 is not None and t1 is not None:
                    b_warm = _ge_fraction_bounds(t0, t1, 35.0)
                    high_soc_warm_sec += _overlap_len(b_ge80, b_warm) * dt
            else:
                b_lt20 = _lt_fraction_bounds(s0, s1, 20.0)
                b_lt10 = _lt_fraction_bounds(s0, s1, 10.0)
                if b_lt20 is not None:
                    bat_soc_lt20_sec += (b_lt20[1] - b_lt20[0]) * dt
                if b_lt10 is not None:
                    bat_soc_lt10_sec += (b_lt10[1] - b_lt10[0]) * dt

    return {
        "observed_sec": observed_sec,
        "on_battery_sec": on_battery_sec,
        "on_ac_sec": on_ac_sec,
        "power_observed_sec": power_sec,
        "battery_power_sec": bat_power_sec,
        "temp_observed_sec": temp_sec,
        "brightness_observed_sec": bright_sec,
        "wh_in": ws_in / 3600.0 if power_sec > 0 else None,
        "wh_out": ws_out / 3600.0 if power_sec > 0 else None,
        "avg_watts": ws_signed / power_sec if power_sec > 0 else None,
        "avg_battery_watts": bat_ws_out / bat_power_sec if bat_power_sec > 0 else None,
        "avg_temp_c": temp_csec / temp_sec if temp_sec > 0 else None,
        "max_temp_c": max_temp,
        "avg_brightness": bright_psec / bright_sec if bright_sec > 0 else None,
        "ac_soc_lt80_sec": ac_soc_lt80_sec,
        "ac_soc_80_95_sec": ac_soc_80_95_sec,
        "ac_soc_ge95_sec": ac_soc_ge95_sec,
        "bat_soc_lt20_sec": bat_soc_lt20_sec,
        "bat_soc_lt10_sec": bat_soc_lt10_sec,
        "high_soc_warm_sec": high_soc_warm_sec,
        "hot_charge_sec": hot_charge_sec,
        "clamshell_ac_sec": clamshell_ac_sec,
        "ext_display_sec": ext_display_sec,
    }


def integrate_samples(
    rows: Sequence[Sequence],
    start: float,
    end: float,
    max_gap: int = MAX_GAP_SEC,
) -> dict:
    return integrate_segments(valid_segments(rows, start, end, max_gap=max_gap))


def find_unobserved_spans(
    timestamps: Sequence[int],
    start: int,
    end: int,
    max_gap: int = MAX_GAP_SEC,
) -> list[dict]:
    """Return unobserved intervals > max_gap within [start, end], flagging window edges."""
    if end <= start:
        return []
    pts = sorted({int(t) for t in timestamps if start <= t <= end})
    if not pts:
        return [{"start_ts": start, "end_ts": end, "duration_sec": end - start, "edge": True}]
    spans: list[dict] = []
    if pts[0] - start > max_gap:
        spans.append({
            "start_ts": start,
            "end_ts": pts[0],
            "duration_sec": pts[0] - start,
            "edge": True,
        })
    for a, b in zip(pts, pts[1:]):
        if b - a > max_gap:
            spans.append({
                "start_ts": a,
                "end_ts": b,
                "duration_sec": b - a,
                "edge": False,
            })
    if end - pts[-1] > max_gap:
        spans.append({
            "start_ts": pts[-1],
            "end_ts": end,
            "duration_sec": end - pts[-1],
            "edge": True,
        })
    return spans
