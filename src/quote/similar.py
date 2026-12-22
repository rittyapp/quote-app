"""類似図面の検索と、見積の整合性チェック(土台)。

目的: 「似た物は似た値段になっているか」を見る。
- 同じ図番 = リピート品。過去の見積単価・実績売値をそのまま参考にできる(最優先で表示)
- 似た形・材質・加工の図面の 見積単価 / 実績売値 / 実績買値 を並べ、この見積だけ外れていないかを見る

似ている度合い(0〜100)は事実(JSON)だけから計算する。価格は使わない(価格で似た物を選ぶと整合性チェックにならない)。
重みは config/similarity.yaml(無ければ下の DEFAULT_WEIGHTS)。

将来: 仕入先の見積(サンプル図面(＠買値) → market/)を図番・品名で引けるようにしたら、
`extra` に {drawing_no, part_name, buy_unit_price, supplier, date} の形で渡すと「仕入実績」として一緒に並ぶ。
"""
from __future__ import annotations

import math
import re
from pathlib import Path
from statistics import median
from typing import Iterable, Optional

import yaml

from .normalize import CONFIG_DIR

DEFAULT_WEIGHTS = {"process": 25, "family": 20, "grade": 10, "size": 25, "features": 10, "surface_heat": 5, "customer": 5}

FAMILY_RULES = [  # 材質の系統(似ているかの判定用)
    (r"^SUS", "stainless"), (r"^(SS|S\d\dC|SCM|SNCM|SK|SUJ|STKM|FC|SPCC|SPHC|SGD)", "steel"),
    (r"^A\d", "aluminum"), (r"^(C\d|銅|黄銅|リン青銅)", "copper"), (r"超硬|タングステン", "carbide"),
    (r"POM|ナイロン|PEEK|PTFE|PC|アクリル|ABS|PPS|塩ビ|ジュラコン|UHMW|PE", "resin"), (r"ゴム", "rubber"),
]


def weights(config_dir=CONFIG_DIR) -> dict:
    p = Path(config_dir) / "similarity.yaml"
    if p.exists():
        return {**DEFAULT_WEIGHTS, **((yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("weights") or {})}
    return dict(DEFAULT_WEIGHTS)


def family(grade: Optional[str]) -> Optional[str]:
    if not grade:
        return None
    for pat, fam in FAMILY_RULES:
        if re.search(pat, grade):
            return fam
    return "other"


def norm_no(s: Optional[str]) -> str:
    """図番の比較用(空白・ハイフン・大小文字の違いを無視。末尾の改訂記号 a/b は残す)。"""
    return re.sub(r"[\s\-_‐－ー]", "", str(s or "")).upper()


def sizes(rec: dict) -> list[float]:
    d = rec.get("dimensions") or {}
    if d.get("diameter_mm") and d.get("length_mm"):
        return sorted([float(d["diameter_mm"]), float(d["diameter_mm"]), float(d["length_mm"])])
    return sorted(float(x) for x in d.get("finished_sizes") or [] if x)


def feature_counts(rec: dict) -> dict:
    f = rec.get("features") or {}
    holes = f.get("holes") or []
    n = lambda kind: sum(int(h.get("count") or 1) for h in holes if h.get("kind") == kind)  # noqa: E731
    return {"holes": sum(int(h.get("count") or 1) for h in holes), "tap": n("tap"), "ream": n("ream"),
            "setups": f.get("setups_estimated") or 0}


def is_drawing(rec: dict) -> bool:
    return rec.get("quote_target") is not False and rec.get("page_kind") in ("drawing", "assembly_drawing")


def score(a: dict, b: dict, w: Optional[dict] = None) -> tuple[float, list[str]]:
    """a と b の似ている度合い(0〜100)と、似ている点の説明。"""
    w = w or DEFAULT_WEIGHTS
    pts, why = 0.0, []
    total = sum(w.values())
    if a.get("process_main") and a.get("process_main") == b.get("process_main"):
        pts += w["process"]; why.append("加工種別")
    ga, gb = (a.get("material") or {}).get("grade"), (b.get("material") or {}).get("grade")
    if family(ga) and family(ga) == family(gb):
        pts += w["family"]; why.append("材質系統")
        if ga == gb:
            pts += w["grade"]; why.append("材質")
    sa, sb = sizes(a), sizes(b)
    if len(sa) == 3 and len(sb) == 3:
        diff = sum(abs(math.log(max(x, 0.1) / max(y, 0.1))) for x, y in zip(sa, sb)) / 3   # 平均の対数比
        s = math.exp(-diff * 1.5)                      # 同寸=1.0、各辺2倍違い≒0.35
        pts += w["size"] * s
        if s > 0.6:
            why.append("大きさ")
    fa, fb = feature_counts(a), feature_counts(b)
    fs = 1 - min(1.0, sum(abs(fa[k] - fb[k]) for k in fa) / max(4, sum(fa.values()) + sum(fb.values())))
    pts += w["features"] * fs
    sh = [(a.get("surface") or {}).get("code") or "NONE", (a.get("heat_treatment") or {}).get("code") or "NONE"]
    if sh == [(b.get("surface") or {}).get("code") or "NONE", (b.get("heat_treatment") or {}).get("code") or "NONE"]:
        pts += w["surface_heat"]; why.append("処理")
    ca, cb = (a.get("header") or {}).get("customer"), (b.get("header") or {}).get("customer")
    if ca and ca == cb:
        pts += w["customer"]; why.append("客先")
    return round(100 * pts / total, 1), why


def _actual(rec: dict) -> tuple[Optional[float], Optional[float], Optional[str]]:
    a = rec.get("actual") or {}
    sell = (a.get("sell") or {}).get("unit_price") or a.get("unit_price")
    lines = (a.get("buy") or {}).get("lines") or []
    qty = (a.get("sell") or {}).get("qty") or a.get("qty") or 1
    buy = sum((l.get("amount") or 0) / (qty if l.get("per") == "ロット" else 1) for l in lines) or None
    date = (a.get("sell") or {}).get("date") or (a.get("buy") or {}).get("date")
    return sell, buy, date


def row(rec: dict, s: float, why: list[str], scope: str) -> dict:
    h, e = rec.get("header") or {}, rec.get("estimate") or {}
    sell, buy, date = _actual(rec)
    return {"id": rec.get("id"), "score": s, "why": why, "scope": scope, "drawing_no": h.get("drawing_no"),
            "part_name": h.get("part_name"), "customer": h.get("customer"), "grade": (rec.get("material") or {}).get("grade"),
            "process": rec.get("process_main"), "size": "×".join(f"{x:g}" for x in sizes(rec)),
            "qty": e.get("qty") or h.get("quantity"), "est_unit_price": e.get("unit_price"),
            "actual_sell": sell, "actual_buy": buy, "actual_date": date,
            "quotes": [q.get("quote_no") for q in rec.get("quotes") or []]}


def find_similar(target: dict, pool: Iterable[tuple[dict, str]], top: int = 15, min_score: float = 55,
                 extra: Optional[list[dict]] = None, config_dir=CONFIG_DIR) -> dict:
    """pool = (rec, scope) の並び。戻り値: same_no(同じ図番)/ similar(似た図面)/ check(整合性の目安)。"""
    w = weights(config_dir)
    tid, tno = target.get("id"), norm_no((target.get("header") or {}).get("drawing_no"))
    same, cand = [], []
    for rec, scope in pool:
        if rec.get("id") == tid or not is_drawing(rec):
            continue
        s, why = score(target, rec, w)
        if tno and len(tno) >= 3 and norm_no((rec.get("header") or {}).get("drawing_no")) == tno:
            same.append(row(rec, 100.0, ["同じ図番"], scope))
        elif s >= min_score:
            cand.append(row(rec, s, why, scope))
    cand.sort(key=lambda r: -r["score"])
    for x in extra or []:   # 仕入実績(将来: market/ から)
        if tno and norm_no(x.get("drawing_no")) == tno:
            same.append({**x, "score": 100.0, "why": ["同じ図番(仕入実績)"], "scope": "market"})
    return {"same_no": same, "similar": cand[:top], "check": consistency(target, same + [r for r in cand[:top] if r["score"] >= 65])}


def consistency(target: dict, rows: list[dict]) -> dict:
    """この見積単価が、似た図面の値段から外れていないかの目安(決めるのは人)。"""
    mine = (target.get("estimate") or {}).get("unit_price")
    ests = [r["est_unit_price"] for r in rows if r.get("est_unit_price") and r.get("scope") != "market"]
    sells = [r["actual_sell"] for r in rows if r.get("actual_sell")]
    out = {"unit_price": mine, "n_est": len(ests), "n_sell": len(sells),
           "median_est": median(ests) if ests else None, "median_sell": median(sells) if sells else None}
    msgs = []
    if mine and sells:
        r = mine / out["median_sell"]
        out["ratio_sell"] = round(r, 2)
        if r > 1.5 or r < 0.67:
            msgs.append(f"似た図面の実績売値(中央値 {out['median_sell']:,.0f}円)と {r:.2f} 倍ずれています")
    if mine and ests:
        r = mine / out["median_est"]
        out["ratio_est"] = round(r, 2)
        if r > 2.0 or r < 0.5:
            msgs.append(f"似た図面の見積単価(中央値 {out['median_est']:,.0f}円)と {r:.2f} 倍ずれています")
    out["messages"] = msgs
    return out
