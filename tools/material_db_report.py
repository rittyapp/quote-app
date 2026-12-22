"""材料屋DB(db/material_prices.jsonl + market/records.jsonl の材料行)と今の材料ルールを比べるレポート。

    python tools/material_db_report.py   → calibration/material_db_report.md

ルールの直し方の提案を出すだけ。config を直すかは人が決める(直したら rule_version を上げる)。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from quote import material_db  # noqa: E402
from quote.estimate import Estimator  # noqa: E402


def main() -> int:
    est = Estimator()
    rows = material_db.compare(est)
    sug = material_db.suggest(rows)
    lines = ["# 材料屋DB と 材料ルールの比較", "",
             f"- ルール版: {est.rules['rule_version']} / DBの行: {len(material_db.load())}(計算できた {len(rows)})",
             f"- フライス賃の提案(確認済みの2F/4F/6Fの行): **{sug['mill_fee_yen_per_dm2']} 円/dm² + {sug['per_piece']} 円/個**(N={sug['n']})"
             f" / 今の設定 {est.cat.pricing.get('mill_fee', {}).get('yen_per_dm2')} 円/dm² + {est.cat.pricing.get('mill_fee', {}).get('per_piece')} 円/個", "",
             "| 状態 | 日付 | 材料屋 | 材質 | 仕上げ | 寸法 | 数量 | 実績単価 | 計算 | 実績/計算 |", "|---|---|---|---|---|---|---:|---:|---:|---:|"]
    for r in sorted(rows, key=lambda x: (x.get("status") != "verified", x.get("date") or "")):
        lines.append(f"| {r.get('status')} | {r.get('date')} | {r.get('supplier')} | {r.get('grade')} | {r.get('finish')} | "
                     f"{'×'.join(f'{x:g}' for x in r['sizes_mm'])} | {r.get('qty')} | {r['unit_price']:,} | {r['model']:,} | {r['ratio']} |")
    lines += ["", "見方: 実績/計算 が 1 より大きい=ルールが安すぎ、小さい=高すぎ。unverified(OCR) の行は読み違いの可能性あり(確認してから使う)。"]
    out = ROOT / "calibration" / "material_db_report.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[:4]))
    print(f"→ {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
