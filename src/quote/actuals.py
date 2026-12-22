"""実績(実際の売値・買値)の入力データと、見積ルールの計算値との比較・補正値の提案。

JSON の "actual"(v2)の形:
{
  "version": 2,
  "sell": {"unit_price": 39000, "qty": 1, "date": "2021-03-23", "source": "見積書 KS21030002",
           "result": "受注"},                       # 受注 / 失注 / 見積のみ / 不明
  "buy": {"supplier": "仕入先A", "date": "2021-03-19", "source": "仕入見積",
          "lines": [{"cat": "加工", "process": "フライス", "amount": 24000, "per": "個", "supplier": ""},
                    {"cat": "外注", "process": "熱処理", "amount": 3000, "per": "ロット"},
                    {"cat": "送料", "process": "送料", "amount": 1000, "per": "ロット"}]},
  "tags": ["特急", "リピート"],                     # 価格に効いた事情(AI考察用)
  "note": "競合あり。前回より1割下げ",               # 自由記述(AI考察用)
  "entered_at": "2026-10-21T20:00:00"
  # 互換用(旧形式・tools/check_calibration.py): unit_price, qty, kind="sell", source
}
旧形式 {"unit_price", "qty", "kind", "source", "purchase_machining", ...} も normalize() で読める。
"""
from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Optional

from .estimate import Estimator, round_price

# 実績入力の分類(画面の選択肢)。cat → 比較に使う計算側のグループ
BUY_CATS = ["材料", "加工", "外注", "送料", "その他"]
BUNDLE = "加工一式(材料込み)"   # 協力工場が材料込みで出した値段(よくある)。計算側の 材料+加工 全部と比べる
PROCESSES = [BUNDLE, "材料", "切断", "旋盤", "フライス", "マシニング", "研削", "放電", "ワイヤー", "樹脂切削", "仕上げ", "組立", "検査",
             "熱処理", "メッキ・表面処理", "送料", "その他"]
RESULTS = ["受注", "失注", "見積のみ", "不明"]
TAGS = ["特急", "リピート", "新規", "相見積", "値引要求", "数量変更", "支給材", "図面変更", "赤字覚悟", "高め提示"]

# 計算側(estimate.machining.items の rate)→ 工程名
RATE_TO_PROCESS = {"LATHE": "旋盤", "MILL": "フライス", "MACHINING": "マシニング", "MACHINING5": "マシニング", "GRIND": "研削",
                   "EDM": "放電", "WEDM": "ワイヤー", "RESIN": "樹脂切削", "CUT": "切断", "DEBURR": "仕上げ",
                   "ASSEMBLY": "組立", "LINING": "ライニング", "INSPECTION": "検査"}
# 実績側の工程名 → 比較用のグループ(フライスとマシニングは同じグループで比べる)
GROUP = {"フライス": "フライス・マシニング", "マシニング": "フライス・マシニング"}


def _grp(p: str) -> str:
    return GROUP.get(p, p)


def normalize(actual: Optional[dict]) -> Optional[dict]:
    """旧形式も含めて v2 に直す(元のdictは変えない)。"""
    if not actual:
        return None
    if actual.get("version") == 2:
        return actual
    a: dict = {"version": 2, "sell": {}, "buy": {"lines": []}, "tags": [], "note": actual.get("note")}
    if actual.get("kind") in (None, "sell") and actual.get("unit_price"):
        m = re.search(r"(20[1-3]\d)[-/年](\d{1,2})[-/月](\d{1,2})", actual.get("source", "") or "")
        a["sell"] = {"unit_price": actual["unit_price"], "qty": actual.get("qty"), "source": actual.get("source"),
                     "date": f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" if m else None, "result": "受注"}
    if actual.get("kind") == "material":
        a["buy"]["lines"].append({"cat": "材料", "process": "材料", "amount": actual.get("material_price"), "per": "個"})
        a["buy"]["source"] = actual.get("source")
    if actual.get("purchase_machining"):
        a["buy"]["lines"].append({"cat": "加工", "process": BUNDLE, "amount": actual["purchase_machining"], "per": "個"})
    if actual.get("purchase_heat"):
        a["buy"]["lines"].append({"cat": "外注", "process": "熱処理", "amount": actual["purchase_heat"], "per": "個"})
    if actual.get("purchase_shipping"):
        a["buy"]["lines"].append({"cat": "送料", "process": "送料", "amount": actual["purchase_shipping"], "per": "ロット"})
    if actual.get("purchase_source"):
        a["buy"]["source"] = actual["purchase_source"]
    a["legacy"] = {k: v for k, v in actual.items()}
    return a


def to_store(a: dict) -> dict:
    """保存用: v2 + 互換キー(unit_price/qty/kind/source)。空の行は捨てる。"""
    a = dict(a)
    a["version"] = 2
    buy = dict(a.get("buy") or {})
    buy["lines"] = [l for l in (buy.get("lines") or []) if l.get("amount") not in (None, "", 0)]
    a["buy"] = buy
    s = a.get("sell") or {}
    if s.get("unit_price"):
        a.update({"unit_price": s["unit_price"], "qty": s.get("qty"), "kind": "sell",
                  "source": " ".join(x for x in [s.get("source") or "", f"({s['date']})" if s.get("date") else ""] if x)})
    else:
        for k in ("unit_price", "kind", "source"):
            a.pop(k, None)
    a["entered_at"] = datetime.now().isoformat(timespec="seconds")
    return a


def model_breakdown(est: Estimator, rec: dict, qty: int) -> dict:
    """計算側の 1個あたり内訳(実績と同じ分類)と、補正なしの売価。"""
    u = est.unit_price(rec, qty)
    groups: dict[str, float] = {}
    if u["material"].get("yen_per_piece") is not None:
        groups["材料"] = u["material"]["yen_per_piece"]
    for it in u["machining"]["items"]:
        g = _grp(RATE_TO_PROCESS.get(it["rate"], "その他"))
        groups[g] = groups.get(g, 0) + it["yen"] / (qty if it["kind"] == "lot" else 1)
    ship = 0.0
    for l in u["outsourcing"]["lines"]:
        g = "熱処理" if l["group"] == "heat" else "メッキ・表面処理" if l["group"] == "surface" else "その他"
        groups[g] = groups.get(g, 0) + l["lot_yen"] / qty
        ship += (l.get("shipping") or 0) / qty
    if ship:
        groups["送料"] = ship
    plain = round_price(u.get("cost_plain", u["cost_per_piece"]) * est.rules["sell_factor"], est.rules["rounding"])
    return {"groups": {k: round(v) for k, v in groups.items()}, "cost": u["cost_per_piece"], "sell_plain": plain,
            "sell_corrected": u["unit_price"], "corrections": u["corrections"]}


def compare(est: Estimator, rec: dict) -> Optional[dict]:
    a = normalize(rec.get("actual"))
    if not a:
        return None
    s, b = a.get("sell") or {}, a.get("buy") or {}
    qty = int(s.get("qty") or (rec.get("header") or {}).get("quantity") or 1)
    if rec.get("page_kind") not in ("drawing", "assembly_drawing") or rec.get("quote_target") is False:
        return None
    m = model_breakdown(est, rec, qty)
    buy_groups: dict[str, float] = {}
    for l in b.get("lines") or []:
        amt = float(l.get("amount") or 0)
        per_piece = amt / qty if l.get("per") == "ロット" else amt
        g = _grp(l.get("process") or l.get("cat") or "その他")
        buy_groups[g] = buy_groups.get(g, 0) + per_piece
    buy_total = sum(buy_groups.values()) if buy_groups else None
    mg = dict(m["groups"])
    if BUNDLE in buy_groups:   # 材料込みの加工一式 → 計算側の 材料+加工(外注・送料以外)をまとめる
        inner = [k for k in mg if k not in ("熱処理", "メッキ・表面処理", "送料", "その他") and k not in buy_groups]
        mg[BUNDLE] = sum(mg.pop(k) for k in inner)
    covered_model = sum(mg[g] for g in buy_groups if g in mg)   # 実績を入れた工程だけの計算額(部分入力でも比べられる)
    rows = []
    order = PROCESSES + list(GROUP.values())
    for g in sorted(set(mg) | set(buy_groups), key=lambda x: order.index(x) if x in order else 99):
        mv, av = mg.get(g), buy_groups.get(g)
        rows.append({"group": g, "model": mv, "actual": round(av) if av is not None else None,
                     "ratio": round(av / mv, 3) if av and mv else None})
    sell = s.get("unit_price")
    # r10.1: 工程・全体の補正は「加工費」に掛ける。売値の実績から、加工費にいくら掛ければ合うかを出す
    #   必要な原価 = 実績売値 ÷ 販売係数 → (必要な原価 − 材料 − 外注・送料) ÷ 計算の加工費
    g = m["groups"]
    fixed = g.get("材料", 0) + sum(g.get(k, 0) for k in ("熱処理", "メッキ・表面処理", "送料", "その他"))
    mach_plain = sum(v for k, v in g.items() if k not in ("材料", "熱処理", "メッキ・表面処理", "送料", "その他"))
    mach_need = None
    if sell and mach_plain:
        need_cost = sell / est.rules["sell_factor"]
        k = (need_cost - fixed) / mach_plain
        mach_need = round(min(max(k, 0.05), 20), 3) if k > 0 else None
    mat_line = next((l for l in rows if l["group"] == "材料" and l["ratio"]), None)
    return {
        "mach_factor_needed": mach_need, "material_ratio": mat_line["ratio"] if mat_line else None,
        "id": rec["id"], "part_name": (rec.get("header") or {}).get("part_name"), "customer": (rec.get("header") or {}).get("customer"),
        "process_main": rec.get("process_main"), "grade": (rec.get("material") or {}).get("grade"), "qty": qty,
        "date": s.get("date") or b.get("date"), "result": s.get("result"), "tags": a.get("tags") or [], "note": a.get("note"),
        "sell_actual": sell, "sell_model_plain": m["sell_plain"], "sell_model": m["sell_corrected"],
        "sell_ratio": round(sell / m["sell_plain"], 3) if sell and m["sell_plain"] else None,   # 実績 ÷ 補正なし計算 = 必要な補正
        "buy_actual": round(buy_total) if buy_total else None, "buy_model": m["cost"],
        "buy_model_covered": round(covered_model) if buy_total else None,
        "buy_ratio": round(buy_total / covered_model, 3) if buy_total and covered_model else None,   # 入力した工程どうしの比
        "buy_complete": bool(buy_total) and abs(covered_model - m["cost"]) < 1,
        "markup_actual": round(sell / buy_total, 3) if sell and buy_total and abs(covered_model - m["cost"]) < 1 else None,  # 買値が全工程そろった時だけ
        "lines": rows,
    }


def _gmean(xs: list[float]) -> Optional[float]:
    xs = [x for x in xs if x and x > 0]
    return round(math.exp(sum(math.log(x) for x in xs) / len(xs)), 3) if xs else None


def _infl(date: Optional[str], inflation: dict) -> float:
    if not date:
        return 1.0
    try:
        return float(inflation.get(int(str(date)[:4]), 1.0))
    except ValueError:
        return 1.0


def summarize(est: Estimator, recs: list[dict], inflation: Optional[dict] = None, use_lost: bool = False) -> dict:
    """全実績から 補正値の提案(全体・客先・加工種別・材質)と、工程ごとの買値のずれを計算する。
    inflation = {年: 係数} を渡すと、古い実績を現在価格に換算してから比べる。失注は既定で除外。"""
    inflation = inflation or {}
    comps = [c for c in (compare(est, r) for r in recs) if c]
    used = [c for c in comps if c["sell_ratio"] and (use_lost or c["result"] != "失注")]
    def r_(c):
        return c["sell_ratio"] * _infl(c["date"], inflation)
    g_all = _gmean([r_(c) for c in used])
    for c in comps:   # 画面用: 物価換算後の比
        f = _infl(c["date"], inflation)
        c["infl"] = f
        c["sell_ratio_adj"] = round(c["sell_ratio"] * f, 3) if c["sell_ratio"] else None
        c["buy_ratio_adj"] = round(c["buy_ratio"] * f, 3) if c["buy_ratio"] else None

    mused = [c for c in used if c.get("mach_factor_needed")]
    def mk(c):
        return c["mach_factor_needed"] * _infl(c["date"], inflation)
    g_mach = _gmean([mk(c) for c in mused])

    def by(key, val=r_, pool=None, base=None):
        pool = used if pool is None else pool
        base = g_all if base is None else base
        out = {}
        for k in sorted({c[key] for c in pool if c[key]}):
            v = _gmean([val(c) for c in pool if c[key] == k])
            out[k] = {"suggest": v, "relative": round(v / base, 3) if v and base else None,
                      "n": sum(1 for c in pool if c[key] == k)}
        return out
    lines: dict[str, list[float]] = {}
    for c in comps:
        for l in c["lines"]:
            if l["ratio"]:
                lines.setdefault(l["group"], []).append(l["ratio"] * _infl(c["date"], inflation))
    mape = (sum(abs(r_(c) - 1) for c in used) / len(used) * 100) if used else None
    return {
        "n_actuals": len(comps), "n_used_for_sell": len(used),
        "global": g_mach, "sell_ratio_all": g_all, "mape_before_pct": round(mape, 1) if mape is not None else None,
        # 客先は売価に掛ける(売値の比)。工程・全体は加工費に掛ける(加工費の必要倍率)。材質は材料費に掛ける(材料の買値の比)
        "by_customer": by("customer"), "by_process": by("process_main", mk, mused, g_mach),
        "by_material": by("grade", lambda c: c["material_ratio"], [c for c in comps if c.get("material_ratio")], 1.0),
        "buy_by_group": {k: {"ratio": _gmean(v), "n": len(v)} for k, v in lines.items()},
        "markup_actual": _gmean([c["markup_actual"] for c in comps]),
        "sell_factor_rule": est.rules["sell_factor"],
        "rows": comps,
        "note": "r10.1: 全体・工程の suggest = 加工費に掛ける倍率(実績売値÷販売係数 から材料・外注を引いて合わせる)。客先 = 実績売値÷計算売価(売価に掛ける)。材質 = 材料の買値÷計算(材料費に掛ける)。relative = 全体と重ねて使う場合",
    }


def export_for_ai(est: Estimator, recs: list[dict], inflation: dict, out_dir) -> "Path":
    """AI考察用の書き出し: calibration/実績データ_for_AI.json と .md(人も読める表)。"""
    import json
    from pathlib import Path
    out_dir = Path(out_dir)
    s = summarize(est, recs, inflation)
    byid = {r["id"]: r for r in recs}
    for row in s["rows"]:
        r = byid[row["id"]]
        row["facts"] = {k: r.get(k) for k in ("header", "material", "surface", "heat_treatment", "dimensions", "features",
                                              "process_main", "precision_class")}
        row["model_items"] = est.unit_price(r, row["qty"])["machining"]["items"]
    meta = {"exported_at": datetime.now().isoformat(timespec="seconds"), "rule_version": est.rules["rule_version"],
            "inflation": inflation, "corrections_now": est.corr, "how_to_read": "docs/実績と考察.md"}
    j = out_dir / "実績データ_for_AI.json"
    j.write_text(json.dumps({"meta": meta, **s}, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    L = [f"# 実績データ(AI考察用) {meta['exported_at']} / ルール {meta['rule_version']}", "",
         f"- 実績 {s['n_actuals']} 件(売値で比較 {s['n_used_for_sell']} 件)/ 補正前のずれ(MAPE) {s['mape_before_pct']}%",
         f"- 全体補正の提案 global = {s['global']} / 実際の販売係数(売値÷買値)= {s['markup_actual']}(ルール {s['sell_factor_rule']})", "",
         "| ID | 品名 | 客先 | 加工 | 材質 | 数量 | 日付 | 結果 | 実売値 | 計算(補正なし) | 比 | 実買値 | 計算原価 | 比 | タグ | メモ |",
         "|---|---|---|---|---|---:|---|---|---:|---:|---:|---:|---:|---:|---|---|"]
    for c in s["rows"]:
        L.append(f"| {c['id']} | {c['part_name']} | {c['customer'] or ''} | {c['process_main']} | {c['grade']} | {c['qty']} | {c['date'] or ''} | "
                 f"{c['result'] or ''} | {c['sell_actual'] or ''} | {c['sell_model_plain']} | {c['sell_ratio'] or ''} | {c['buy_actual'] or ''} | "
                 f"{c['buy_model']} | {c['buy_ratio'] or ''} | {' '.join(c['tags'])} | {c['note'] or ''} |")
    L += ["", "## 工程ごとの買値のずれ(実績÷計算)", "", "| 工程 | 比 | 件数 |", "|---|---:|---:|"]
    L += [f"| {k} | {v['ratio']} | {v['n']} |" for k, v in s["buy_by_group"].items()]
    (out_dir / "実績データ_for_AI.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    return j
