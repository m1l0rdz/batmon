"""Parser for external displays and clamshell (lid) state.

Uses fixed Apple commands only. Strips hardware serials and UUIDs so stored
context and exports contain no uniquely identifying display serial numbers.
"""
from __future__ import annotations

import json
import re
import subprocess
from typing import Optional

SP_DISPLAYS_CMD = ["/usr/sbin/system_profiler", "SPDisplaysDataType", "-json"]
CLAMSHELL_CMD = ["/usr/sbin/ioreg", "-r", "-k", "AppleClamshellState", "-d", "4"]

_HZ_RE = re.compile(r"@\s*(\d+(?:\.\d+)?)\s*Hz", re.IGNORECASE)
_CLAMSHELL_RE = re.compile(r'"AppleClamshellState"\s*=\s*(Yes|No)', re.IGNORECASE)


def _clean_name(value) -> str:
    if not isinstance(value, str):
        return ""
    # Strip control characters and cap length; never include serial fields.
    cleaned = " ".join(value.split())[:60]
    return cleaned


def parse_display_context(sp_json: str, clamshell_text: str) -> dict:
    clamshell: Optional[bool] = None
    if isinstance(clamshell_text, str) and clamshell_text:
        m = _CLAMSHELL_RE.search(clamshell_text)
        if m:
            clamshell = m.group(1).lower() == "yes"

    external_names: list[str] = []
    internal_hz: Optional[float] = None
    if isinstance(sp_json, str) and sp_json.strip():
        try:
            payload = json.loads(sp_json)
            gpus = payload.get("SPDisplaysDataType", [])
            for gpu in gpus if isinstance(gpus, list) else []:
                if not isinstance(gpu, dict):
                    continue
                ndrvs = gpu.get("spdisplays_ndrvs", [])
                for disp in ndrvs if isinstance(ndrvs, list) else []:
                    if not isinstance(disp, dict):
                        continue
                    online = str(disp.get("spdisplays_online", "spdisplays_yes")).lower()
                    if "no" in online or "false" in online:
                        continue
                    conn_type = str(disp.get("spdisplays_connection_type", "")).lower()
                    disp_type = str(disp.get("spdisplays_display_type", "")).lower()
                    name = _clean_name(disp.get("_name"))
                    is_internal = (
                        "internal" in conn_type
                        or "built-in" in disp_type
                        or name.lower() in ("color lcd", "built-in retina display", "liquid retina xdr")
                    )
                    res = str(disp.get("_spdisplays_resolution", ""))
                    hz_match = _HZ_RE.search(res)
                    if is_internal:
                        if hz_match and internal_hz is None:
                            internal_hz = float(hz_match.group(1))
                    else:
                        label = name or "External display"
                        if label not in external_names:
                            external_names.append(label)
        except (ValueError, TypeError, AttributeError):
            pass

    return {
        "clamshell": clamshell,
        "external_display": bool(external_names),
        "external_names": external_names[:4],
        "internal_hz": internal_hz,
    }


def read_display_context() -> dict:
    sp_text = ""
    clam_text = ""
    try:
        sp_text = subprocess.check_output(
            SP_DISPLAYS_CMD, timeout=8, stderr=subprocess.DEVNULL
        ).decode("utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        clam_text = subprocess.check_output(
            CLAMSHELL_CMD, timeout=4, stderr=subprocess.DEVNULL
        ).decode("utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        pass
    return parse_display_context(sp_text, clam_text)
