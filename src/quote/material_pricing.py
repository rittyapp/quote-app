"""材料価格 = 重量 × 基準単価 × k1(仕入区分) × k2(小口) × k3(市況) + 固定費。

未設定(null)の値があれば推測せず status=NEEDS_INPUT で理由を返す(誤った見積より空欄を優先)。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

from .normalize import Catalog


@dataclass
class MaterialPrice:
    price_yen: Optional[float]
    status: str                      # OK / NEEDS_INPUT
    reasons: list[str] = field(default_factory=list)
    breakdown: dict = field(default_factory=dict)


def _k2(catalog: Catalog, kg: float) -> float:
    for b in catalog.pricing.get("k2_bands", [{"max_kg": 1e9, "k": 1.0}]):
        if kg <= b["max_kg"]:
            return float(b["k"])
    return 1.0


def _round(x: float, cfg: dict) -> float:
    unit = cfg.get("unit", 1) or 1
    mode = cfg.get("mode", "nearest")
    q = x / unit
    q = math.ceil(q) if mode == "up" else math.floor(q) if mode == "down" else round(q)
    return q * unit


def compute_material_price(
    grade: Optional[str],
    supply_code: Optional[str],
    stock_weight_g: Optional[float],
    qty: int = 1,
    catalog: Optional[Catalog] = None,
) -> MaterialPrice:
    cat = catalog or Catalog()
    reasons: list[str] = []
    if not grade:
        reasons.append("材質が未確定")
    if not supply_code:
        reasons.append("仕入れ材料(材料)が未確定")
    if not stock_weight_g or stock_weight_g <= 0:
        reasons.append("材料重量が未確定")
    base = cat.base_price(grade) if grade else None
    if grade and base is None:
        reasons.append(f"基準単価が未設定: {grade}(materials.yaml)")
    k1 = cat.k1(supply_code) if supply_code else None
    if supply_code and k1 is None:
        reasons.append(f"k1(仕入区分係数)が未設定: {supply_code}(calibrate_material.py で校正)")
    if reasons:
        return MaterialPrice(None, "NEEDS_INPUT", reasons)

    kg = stock_weight_g / 1000.0
    k2 = _k2(cat, kg)
    k3 = float(cat.materials.get("market", {}).get("market_factor", 1.0))
    fees = cat.pricing.get("fixed_fees", {})
    fixed = float(fees.get("cut_per_piece", 0)) + float(fees.get("delivery_per_order", 0)) / max(qty, 1)
    body = kg * base * k1 * k2 * k3
    price = 0.0 if k1 == 0 else max(body + fixed, float(fees.get("min_price", 0)))   # 支給材(k1=0)は0円
    price = _round(price, cat.pricing.get("rounding", {}))
    return MaterialPrice(
        price,
        "OK",
        [],
        {"weight_kg": kg, "base_yen_per_kg": base, "k1": k1, "k2": k2, "k3": k3, "fixed_fees_yen": fixed, "body_yen": body},
    )
