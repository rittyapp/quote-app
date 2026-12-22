"""過去の実績(TXT/CSV/JSON)から k1(仕入区分係数)を逆算して提案する。

使い方:  python tools/calibrate_material.py calibration/ --out calibration/suggested_k1.yaml
  - 入力: 実績TXT/CSV(列: 材質, 材料, 材料価格(円), 重さ(g) または 材料重量(g)) と JSON(material_pricing.actual_yen)
  - k1 = (実績材料価格 - 固定費) ÷ (材料重量kg × 基準単価 × k2 × k3)   ※仕入区分ごとの中央値
  - 件数 5件以上で status=calibrated、未満は provisional。config は自動では書き換えない(提案のみ)。
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import yaml  # noqa: E402

from quote.material_pricing import _k2  # noqa: E402
from quote.normalize import Catalog  # noqa: E402


def _num(v):
    try:
        return float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def load_rows(paths: list[Path]) -> list[dict]:
    rows: list[dict] = []
    for p in paths:
        if p.suffix.lower() == ".json":
            d = json.loads(p.read_text(encoding="utf-8-sig"))
            m, w, mp = d.get("material", {}), d.get("weights", {}), d.get("material_pricing", {})
            rows.append({
                "file": p.name, "grade": m.get("grade") or m.get("grade_raw"),
                "supply": m.get("supply_code") or m.get("supply_raw"),
                "weight_g": w.get("stock_g") or w.get("finished_g"),
                "price": mp.get("actual_yen"), "qty": (d.get("header") or {}).get("quantity") or 1,
            })
        else:
            text = p.read_text(encoding="utf-8-sig")
            delim = "\t" if "\t" in text.splitlines()[0] else ","
            for r in csv.DictReader(text.splitlines(), delimiter=delim):
                rows.append({
                    "file": p.name, "grade": r.get("材質"), "supply": r.get("材料"),
                    "weight_g": _num(r.get("材料重量(g)")) or _num(r.get("重さ(g)")),
                    "price": _num(r.get("材料価格(円)")), "qty": 1,
                })
    return rows


def suggest(rows: list[dict], cat: Catalog) -> dict:
    groups: dict[str, list[tuple[float, str]]] = {}
    skipped: list[str] = []
    k3 = float(cat.materials.get("market", {}).get("market_factor", 1.0))
    fees = cat.pricing.get("fixed_fees", {})
    for r in rows:
        g = cat.grade(r["grade"]).code
        s = cat.supply_form(r["supply"]).code
        base = cat.base_price(g) if g else None
        w, price = _num(r["weight_g"]), _num(r["price"])
        if not (g and s and base and w and price):
            skipped.append(f"{r['file']}: grade={r['grade']!r} supply={r['supply']!r} (正規化/単価/重量/価格のいずれか不足)")
            continue
        kg = w / 1000.0
        fixed = float(fees.get("cut_per_piece", 0)) + float(fees.get("delivery_per_order", 0)) / max(r["qty"], 1)
        k1 = (price - fixed) / (kg * base * _k2(cat, kg) * k3)
        groups.setdefault(s, []).append((k1, g))
    out = {}
    for s, vals in groups.items():
        ks = [v[0] for v in vals]
        out[s] = {
            "k1": round(statistics.median(ks), 3), "n": len(ks), "min": round(min(ks), 3), "max": round(max(ks), 3),
            "status": "calibrated" if len(ks) >= 5 else "provisional",
            "by_grade": sorted({v[1] for v in vals}),
        }
    return {"suggestions": out, "skipped": skipped}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("folder", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--config", type=Path, default=None)
    a = ap.parse_args()
    cat = Catalog(a.config) if a.config else Catalog()
    files = sorted(p for p in a.folder.rglob("*") if p.suffix.lower() in {".txt", ".csv", ".json"})
    res = suggest(load_rows(files), cat)
    print(f"{'仕入区分':<18}{'k1(中央値)':>12}{'件数':>6}{'最小':>9}{'最大':>9}  状態")
    for s, v in sorted(res["suggestions"].items()):
        print(f"{s:<18}{v['k1']:>12}{v['n']:>6}{v['min']:>9}{v['max']:>9}  {v['status']}")
    for m in res["skipped"]:
        print("skip:", m)
    if a.out:
        a.out.write_text(yaml.safe_dump(res["suggestions"], allow_unicode=True, sort_keys=True), encoding="utf-8")
        print("→", a.out)


if __name__ == "__main__":
    main()
