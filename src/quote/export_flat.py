"""JSON(正本) → TXT(タブ区切り・平坦化)。先頭19列は社内サンプルと同一。項目は末尾に追加し、既存列は変えない。"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from .schema import DrawingRecord

FIXED = [
    "客先", "図番", "品名", "材質", "表面処理", "材料形状", "サイズ1", "サイズ2", "サイズ3", "加工",
    "工程1", "工程2", "工程3", "工程4", "工程5", "工程6", "重さ(g)", "材料", "材料価格(円)",
]
EXTRA = [
    "材料系統", "材料重量(g)", "穴数", "タップ数", "リーマ数", "段取り数",
    "材料基準単価(円/kg)", "材料補正1", "材料補正2", "材料補正3", "材料価格状態", "status", "信頼度",
]
PROCESS_LABEL = {
    "mill": "フライス", "lathe": "旋盤", "lathe+mill": "旋盤+フライス", "cut_weld": "切削溶接",
    "resin": "樹脂切削", "fabrication": "製缶・溶接", "other": "その他",
}


def _fmt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.2f}".rstrip("0").rstrip(".")
    return str(v).replace("\t", " ").replace("\r", " ").replace("\n", " ")


SHAPE_LABEL = {"flat": "ブロック", "round": "丸棒", "hex": "六角", "sheet": "板", "spring": "ばね"}
_SUPPLY_LABEL: dict = {}


def _supply_label(code):
    if not code:
        return None
    if not _SUPPLY_LABEL:
        from .normalize import Catalog
        _SUPPLY_LABEL.update({f["code"]: f["label"] for f in Catalog().supply["forms"]})
    return _SUPPLY_LABEL.get(code, code)


def _shape_label(rec) -> str | None:
    sh = rec.material.shape
    s = sorted(rec.dimensions.finished_sizes)
    if sh == "flat" and s and s[0] <= 6:
        return "板"
    return SHAPE_LABEL.get(sh, sh)


def record_to_row(rec: DrawingRecord) -> dict[str, str]:
    sizes = sorted(rec.dimensions.finished_sizes)  # 常に小さい順
    mp = rec.material_pricing
    price = mp.actual_yen if mp.actual_yen is not None else mp.price_yen
    row: dict[str, object] = {
        "客先": rec.header.customer, "図番": rec.header.drawing_no, "品名": rec.header.part_name,
        "材質": rec.material.grade or rec.material.grade_raw,
        "表面処理": rec.surface.raw, "材料形状": _shape_label(rec),
        "サイズ1": sizes[0] if sizes else None, "サイズ2": sizes[1] if sizes else None, "サイズ3": sizes[2] if sizes else None,
        "加工": PROCESS_LABEL.get(rec.process_main or "", rec.process_main),
        "重さ(g)": rec.weights.finished_g,
        "材料": rec.material.supply_raw or _supply_label(rec.material.supply_code), "材料価格(円)": price,
        "材料系統": rec.material.system, "材料重量(g)": rec.weights.stock_g,
        "穴数": rec.features.hole_count, "タップ数": rec.features.tap_count, "リーマ数": rec.features.reamer_count,
        "段取り数": rec.features.setups_estimated,
        "材料基準単価(円/kg)": mp.base_price_yen_per_kg, "材料補正1": mp.k1, "材料補正2": mp.k2, "材料補正3": mp.k3,
        "材料価格状態": mp.status, "status": rec.quality.status, "信頼度": rec.quality.confidence_overall,
    }
    for i, step in enumerate(sorted(rec.process_steps, key=lambda s: s.seq), start=1):
        row[f"工程{i}"] = step.label
    return {k: _fmt(v) for k, v in row.items()}


def columns_for(row: dict[str, str]) -> list[str]:
    more = sorted((k for k in row if k.startswith("工程") and k not in FIXED), key=lambda k: int(k[2:]))
    return FIXED + EXTRA + more


def to_txt(rec: DrawingRecord) -> str:
    row = record_to_row(rec)
    cols = columns_for(row)
    return "\t".join(cols) + "\r\n" + "\t".join(row.get(c, "") for c in cols) + "\r\n"


def write_txt(rec: DrawingRecord, path: str | Path) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as f:   # Path.write_text(newline=) は Python 3.10 から。PCは 3.9(2026-10-30)
        f.write(to_txt(rec))


def merge_txt(records: list[DrawingRecord]) -> str:
    """複数図面を1枚の一覧(タブ区切り)にまとめる。"""
    rows = [record_to_row(r) for r in records]
    cols = FIXED + EXTRA
    extra_proc = sorted({k for r in rows for k in r if k.startswith("工程") and k not in FIXED}, key=lambda k: int(k[2:]))
    cols += extra_proc
    return "\r\n".join(["\t".join(cols)] + ["\t".join(r.get(c, "") for c in cols) for r in rows]) + "\r\n"
