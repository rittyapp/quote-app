"""【旧・簡易モデル】加工特徴 → 加工時間。v0.3 以降の見積は src/quote/estimate.py(config/estimate_rules.yaml)を使う。テスト互換のため残す。

単位時間が未入力(null)の特徴が1つでもあれば、推測せず status=NEEDS_INPUT と不足項目を返す。
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import yaml

from .normalize import CONFIG_DIR
from .schema import DrawingRecord

_HOLE_UNIT = {
    "through": "drill_per_hole", "blind": "drill_per_hole", "other": "drill_per_hole",
    "tap": "tap_per_hole", "reamer": "reamer_per_hole", "pin": "reamer_per_hole",
    "counterbore": "counterbore_per_hole",
}


def load_times(config_dir: Path | str = CONFIG_DIR) -> dict:
    return yaml.safe_load((Path(config_dir) / "machining_times.yaml").read_text(encoding="utf-8"))


def estimate_machining(rec: DrawingRecord, cfg: Optional[dict] = None, qty: Optional[int] = None) -> dict:
    cfg = cfg or load_times()
    units = cfg.get("unit_minutes", {})
    f = rec.features
    qty = qty or rec.header.quantity or 1
    items: list[dict] = []
    missing: list[str] = []

    def add(name: str, count: int):
        if not count:
            return
        u = units.get(name)
        if u is None:
            missing.append(f"unit_minutes.{name}")
            return
        items.append({"name": name, "count": count, "unit_min": u, "minutes": count * u})

    for h in f.holes:
        add(_HOLE_UNIT[h.kind], h.count)
    for name, count in [
        ("pocket_each", f.pocket_count), ("slot_each", f.slot_count), ("groove_each", f.groove_count),
        ("thread_cut_each", f.thread_cut_count), ("chamfer_each", f.chamfer_count), ("taper_each", f.taper_count),
        ("face_each", f.faces_to_machine or 0), ("tight_tolerance_each", f.tight_tolerance_dims),
    ]:
        add(name, count)
    add("per_part_base", 1)

    setup_min = None
    if f.setups_estimated is None:
        missing.append("features.setups_estimated(段取り数が未算出)")
    elif cfg.get("setup_minutes_per_setup") is None:
        missing.append("setup_minutes_per_setup")
    else:
        setup_min = f.setups_estimated * cfg["setup_minutes_per_setup"]

    if missing:
        return {"status": "NEEDS_INPUT", "reasons": missing, "items": items}

    tf = cfg.get("time_factor", {})
    factor = (tf.get("by_material") or {}).get(rec.material.grade, tf.get("default", 1.0))
    per_part = sum(i["minutes"] for i in items) * factor
    return {
        "status": "OK", "reasons": [], "items": items, "factor": factor,
        "per_part_min": per_part, "setup_min": setup_min,
        "total_min_for_qty": per_part * qty + setup_min, "qty": qty,
        "per_part_min_with_setup": per_part + setup_min / qty,
    }
