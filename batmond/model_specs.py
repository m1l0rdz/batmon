"""Verified Apple Silicon MacBook model specifications and privacy-safe battery IDs.

Unknown hardware identifiers return only {'identifier': model} without guessing
adapter or fast-charge wattages.
"""
from __future__ import annotations

import hashlib
from typing import Optional

# Verified Apple Silicon laptop specifications (nominal Wh and fast-charge adapter W).
_EXACT_MODELS: dict[str, dict] = {
    # MacBook Air
    "MacBookAir10,1": {"name": "MacBook Air 13-inch (M1, 2020)", "nominal_wh": 49.9, "recommended_adapter_w": 30},
    "Mac14,2": {"name": "MacBook Air 13-inch (M2, 2022)", "nominal_wh": 52.6, "recommended_adapter_w": 30, "fast_charge_reference_w": 67},
    "Mac14,15": {"name": "MacBook Air 15-inch (M2, 2023)", "nominal_wh": 66.5, "recommended_adapter_w": 35, "fast_charge_reference_w": 70},
    "Mac15,12": {"name": "MacBook Air 13-inch (M3, 2024)", "nominal_wh": 52.6, "recommended_adapter_w": 30, "fast_charge_reference_w": 70},
    "Mac15,13": {"name": "MacBook Air 15-inch (M3, 2024)", "nominal_wh": 66.5, "recommended_adapter_w": 35, "fast_charge_reference_w": 70},
    "Mac16,12": {"name": "MacBook Air 13-inch (M4, 2025)", "nominal_wh": 53.8, "recommended_adapter_w": 30, "fast_charge_reference_w": 70},
    "Mac16,13": {"name": "MacBook Air 15-inch (M4, 2025)", "nominal_wh": 66.5, "recommended_adapter_w": 35, "fast_charge_reference_w": 70},
    # MacBook Pro 13-inch
    "MacBookPro17,1": {"name": "MacBook Pro 13-inch (M1, 2020)", "nominal_wh": 58.2, "recommended_adapter_w": 61},
    "Mac14,7": {"name": "MacBook Pro 13-inch (M2, 2022)", "nominal_wh": 58.2, "recommended_adapter_w": 67},
    # MacBook Pro 14-inch & 16-inch (M1 Pro/Max - M4 Pro/Max)
    "MacBookPro18,3": {"name": "MacBook Pro 14-inch (M1 Pro, 2021)", "nominal_wh": 70.0, "recommended_adapter_w": 67, "fast_charge_reference_w": 96},
    "MacBookPro18,4": {"name": "MacBook Pro 14-inch (M1 Max, 2021)", "nominal_wh": 70.0, "recommended_adapter_w": 96, "fast_charge_reference_w": 96},
    "MacBookPro18,1": {"name": "MacBook Pro 16-inch (M1 Pro, 2021)", "nominal_wh": 100.0, "recommended_adapter_w": 140, "fast_charge_reference_w": 140},
    "MacBookPro18,2": {"name": "MacBook Pro 16-inch (M1 Max, 2021)", "nominal_wh": 100.0, "recommended_adapter_w": 140, "fast_charge_reference_w": 140},
    "Mac14,9": {"name": "MacBook Pro 14-inch (M2 Pro, 2023)", "nominal_wh": 70.0, "recommended_adapter_w": 67, "fast_charge_reference_w": 96},
    "Mac14,5": {"name": "MacBook Pro 14-inch (M2 Max, 2023)", "nominal_wh": 70.0, "recommended_adapter_w": 96, "fast_charge_reference_w": 96},
    "Mac14,10": {"name": "MacBook Pro 16-inch (M2 Pro, 2023)", "nominal_wh": 100.0, "recommended_adapter_w": 140, "fast_charge_reference_w": 140},
    "Mac14,6": {"name": "MacBook Pro 16-inch (M2 Max, 2023)", "nominal_wh": 100.0, "recommended_adapter_w": 140, "fast_charge_reference_w": 140},
    "Mac15,3": {"name": "MacBook Pro 14-inch (M3, 2023)", "nominal_wh": 70.0, "recommended_adapter_w": 70, "fast_charge_reference_w": 96},
    "Mac15,6": {"name": "MacBook Pro 14-inch (M3 Pro, 2023)", "nominal_wh": 72.4, "recommended_adapter_w": 70, "fast_charge_reference_w": 96},
    "Mac15,8": {"name": "MacBook Pro 14-inch (M3 Max, 2023)", "nominal_wh": 72.4, "recommended_adapter_w": 96, "fast_charge_reference_w": 96},
    "Mac15,10": {"name": "MacBook Pro 14-inch (M3 Max, 2023)", "nominal_wh": 72.4, "recommended_adapter_w": 96, "fast_charge_reference_w": 96},
    "Mac15,7": {"name": "MacBook Pro 16-inch (M3 Pro, 2023)", "nominal_wh": 100.0, "recommended_adapter_w": 140, "fast_charge_reference_w": 140},
    "Mac15,9": {"name": "MacBook Pro 16-inch (M3 Max, 2023)", "nominal_wh": 100.0, "recommended_adapter_w": 140, "fast_charge_reference_w": 140},
    "Mac15,11": {"name": "MacBook Pro 16-inch (M3 Max, 2023)", "nominal_wh": 100.0, "recommended_adapter_w": 140, "fast_charge_reference_w": 140},
    "Mac16,1": {"name": "MacBook Pro 14-inch (M4, 2024)", "nominal_wh": 72.4, "recommended_adapter_w": 70, "fast_charge_reference_w": 96},
    "Mac16,8": {"name": "MacBook Pro 14-inch (M4 Pro, 2024)", "nominal_wh": 72.4, "recommended_adapter_w": 70, "fast_charge_reference_w": 96},
    "Mac16,6": {"name": "MacBook Pro 14-inch (M4 Max, 2024)", "nominal_wh": 72.4, "recommended_adapter_w": 96, "fast_charge_reference_w": 96},
    "Mac16,7": {"name": "MacBook Pro 16-inch (M4 Pro, 2024)", "nominal_wh": 100.0, "recommended_adapter_w": 140, "fast_charge_reference_w": 140},
    "Mac16,5": {"name": "MacBook Pro 16-inch (M4 Max, 2024)", "nominal_wh": 100.0, "recommended_adapter_w": 140, "fast_charge_reference_w": 140},
}

# M5 generation identifiers where 14-inch (~6200 mAh / 72.4 Wh) and 16-inch (~8600 mAh / 100 Wh)
# may share or split identifiers across configurations; disambiguate safely when design mAh is known.
_M5_PRO_IDS = {"Mac17,6", "Mac17,7", "Mac17,8", "Mac17,9"}


def lookup_model(identifier: Optional[str], design_capacity_mah: Optional[float] = None) -> dict:
    if not identifier or not isinstance(identifier, str):
        return {}
    ident = identifier.strip()
    if not ident:
        return {}
    if ident in _EXACT_MODELS:
        return dict(identifier=ident, **_EXACT_MODELS[ident])
    if ident in _M5_PRO_IDS:
        if design_capacity_mah is not None and design_capacity_mah >= 7500:
            return {
                "identifier": ident,
                "name": "MacBook Pro 16-inch (M5 Pro/Max, 2026)",
                "nominal_wh": 100.0,
                "recommended_adapter_w": 140,
                "fast_charge_reference_w": 140,
            }
        if design_capacity_mah is not None and 5000 <= design_capacity_mah < 7500:
            return {
                "identifier": ident,
                "name": "MacBook Pro 14-inch (M5 Pro/Max, 2026)",
                "nominal_wh": 72.4,
                "recommended_adapter_w": 70,
                "fast_charge_reference_w": 96,
            }
        return {
            "identifier": ident,
            "name": "MacBook Pro (M5 Pro/Max, 2026)",
        }
    return {"identifier": ident}


def nominal_pack_wh(
    identifier: Optional[str] = None,
    design_capacity_mah: Optional[float] = None,
    nominal_voltage_mv: float = 11400.0,
) -> Optional[float]:
    spec = lookup_model(identifier, design_capacity_mah=design_capacity_mah)
    if spec.get("nominal_wh"):
        return float(spec["nominal_wh"])
    if design_capacity_mah and design_capacity_mah > 0 and nominal_voltage_mv > 0:
        return round((design_capacity_mah / 1000.0) * (nominal_voltage_mv / 1000.0), 2)
    return None


def compute_battery_id(
    model_id: Optional[str],
    serial_hash: Optional[str],
    design_capacity_mah: Optional[float],
) -> str:
    if not serial_hash and not model_id and not design_capacity_mah:
        return "legacy"
    token = f"{model_id or 'unknown'}:{serial_hash or 'noserial'}:{int(round(design_capacity_mah or 0))}"
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]
