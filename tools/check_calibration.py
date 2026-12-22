"""実績(見積書・注文書の価格)と、見積ルールの計算値を比べる → calibration/report.md

    python tools/check_calibration.py

- 対象: 【2】見積もり中 と 【3】見積もり済み の JSON のうち "actual" を持つもの
- 実績の年 → 現在価格への換算係数は calibration/settings.yaml の inflation(年ごと)
- 出力: 図面ごとの 計算/実績 の比、MAPE、補正値の提案(加工種別ごとの 実績/計算 の幾何平均)
- config は自動で書き換えない。提案を見て config/corrections.yaml を人が決める
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from quote.estimate import Estimator  # noqa: E402
from quote.paths import DONE, WORK  # noqa: E402

SETTINGS = ROOT / "calibration" / "settings.yaml"


def load_settings() -> dict:
    return yaml.safe_load(SETTINGS.read_text(encoding="utf-8")) if SETTINGS.exists() else {"inflation": {}}


def year_of(src: str) -> int | None:
    import re
    m = re.search(r"(20[1-3]\d)[-/年]\d{1,2}", src or "")
    return int(m.group(1)) if m else None


def main() -> None:
    est = Estimator()
    st = load_settings()
    rows = []
    for jp in sorted(list(WORK.glob("*/*_p*.json")) + list(DONE.glob("*/*_p*.json"))):
        rec = json.loads(jp.read_text(encoding="utf-8"))
        a = rec.get("actual")
        if not a:
            continue
        if a.get("version") == 2 and not a.get("unit_price"):
            lines = (a.get("buy") or {}).get("lines") or []
            mat = [l for l in lines if l.get("process") == "材料"]
            if not mat:
                continue                       # 売値も材料買値も無い実績はここでは比べない(アプリの実績集計で見る)
            a = {"kind": "material", "material_price": mat[0]["amount"], "source": (a.get("buy") or {}).get("source", "")}
        y = year_of(a.get("source", "")) or year_of(rec["id"])
        infl = float((st.get("inflation") or {}).get(y, 1.0))
        if a.get("kind") == "material":
            r = est.material_cost(rec, [])
            calc, act = r.get("yen_per_piece"), a["material_price"] * infl
            label = "材料費のみ"
        else:
            e = est.estimate(rec, qty=a.get("qty"))
            calc, act = e["unit_price"], a["unit_price"] * infl
            label = "売価単価"
        rows.append({"id": rec["id"], "part": rec["header"].get("part_name"), "process": rec.get("process_main"),
                     "kind": label, "qty": a.get("qty"), "year": y, "infl": infl, "actual_raw": a.get("unit_price") or a.get("material_price"),
                     "actual_now": round(act), "calc": calc, "ratio": (calc / act) if calc and act else None})
    sell = [r for r in rows if r["kind"] == "売価単価" and r["ratio"]]
    mape = sum(abs(r["ratio"] - 1) for r in sell) / len(sell) * 100 if sell else None
    by_proc: dict[str, list[float]] = {}
    for r in sell:
        by_proc.setdefault(r["process"], []).append(r["ratio"])
    sugg = {p: round(1 / math.exp(sum(math.log(x) for x in v) / len(v)), 2) for p, v in by_proc.items()}
    allg = round(1 / math.exp(sum(math.log(r["ratio"]) for r in sell) / len(sell)), 2) if sell else None

    lines = ["# 校正レポート(実績 vs 見積ルール)", "",
             f"- ルール版: {est.rules['rule_version']} / 実績の現在価格換算: calibration/settings.yaml", ""]
    lines += ["| 図面ID | 品名 | 加工 | 比較 | 数量 | 実績(当時) | 換算 | 実績(現在換算) | 計算 | 計算/実績 |",
              "|---|---|---|---|---:|---:|---:|---:|---:|---:|"]
    for r in rows:
        lines.append(f"| {r['id']} | {r['part']} | {r['process']} | {r['kind']} | {r['qty'] or ''} | {r['actual_raw']:,} | ×{r['infl']} | "
                     f"{r['actual_now']:,} | {r['calc']:,} | {r['ratio']:.2f} |" if r["ratio"] else f"| {r['id']} | 計算不可 |")
    lines += ["", f"- 売価のMAPE(平均絶対誤差率): **{mape:.0f}%**(N={len(sell)})" if mape is not None else "- 売価の実績なし",
              f"- 全体の補正値の提案(global): **{allg}**(実績/計算の幾何平均)",
              f"- 加工種別ごとの補正値の提案(by_process): {sugg}", "",
              "注意: N が少ない(各1〜2件)ので、提案はそのまま使わず傾向として見ること。",
              "実績が増えたら JSON に \"actual\" を入れて再実行する(docs/見積ルール.md §7)。"]
    out = ROOT / "calibration" / "report.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
