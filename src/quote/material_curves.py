"""材料ごとの価格の曲線(2026-10-30 ユーザー指示)

図面詳細の「材料候補」の下に、過去に出てきた材料(材質)ごとのタブを作るためのデータ。
  白銅曲線   : 白銅の見積(Web見積・見積もり確定のCSV)の 1個の金額 と 材料の重さ(kg)
  ユーザー曲線: ユーザーが入力した材料費(原価タブ・一覧の直接入力)と 重さ(kg)。白銅の見積・解析の値は入れない
  補正案     : 解析の計算値(重量×単価×係数) と 白銅の見積 の関係を 「倍率×計算値 + 定額」 で当てはめた物
              (corrections.yaml の by_material / by_material_fixed / by_material_min に入る)
近似線は 5件以上(重さが違う物)ある時だけ引く。履歴の 1% 以下の材料はタブを作らない。
"""
from __future__ import annotations

import math
import re
import time
import unicodedata
from typing import Optional

MIN_FIT = 5
MIN_SHARE = 0.01
_cache = {"at": 0.0, "val": None}


def _nums(size) -> list[float]:
    t = unicodedata.normalize("NFKC", str(size or "")).lower().replace("×", "x").replace("*", "x")
    out = []
    for p in t.split("x"):
        m = re.search(r"\d+(?:\.\d+)?", p)
        if m:
            out.append(float(m.group()))
    return out


def size_kg(size, dens: Optional[float]) -> Optional[float]:
    """白銅のサイズ → 重さ(kg)。3つ = 板・角(厚さx巾x長さ)、2つ = 丸棒(径x長さ)。それ以外は分からない"""
    n = _nums(size)
    if not dens or any(x <= 0 for x in n):
        return None
    if len(n) == 3:
        v = n[0] * n[1] * n[2] / 1000.0
    elif len(n) == 2:
        v = math.pi / 4 * n[0] ** 2 * n[1] / 1000.0
    else:
        return None
    return v * dens / 1000.0


def fit(pts: list) -> Optional[dict]:
    """y = a·x + b(最小二乗)。重さの違う点が MIN_FIT 未満なら None"""
    xs = [p["x"] for p in pts]
    if len({round(x, 4) for x in xs}) < MIN_FIT:
        return None
    n = len(pts)
    mx, my = sum(xs) / n, sum(p["y"] for p in pts) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 0:
        return None
    a = sum((p["x"] - mx) * (p["y"] - my) for p in pts) / sxx
    b = my - a * mx
    ss = sum((p["y"] - my) ** 2 for p in pts) or 1e-9
    r2 = 1 - sum((p["y"] - (a * p["x"] + b)) ** 2 for p in pts) / ss
    return {"a": round(a, 4), "b": round(b, 1), "n": n, "r2": round(r2, 3)}


def _g(d, *ks, default=None):
    for k in ks:
        if not isinstance(d, dict):
            return default
        d = d.get(k)
    return default if d is None else d


def collect(recs: list, est) -> dict:
    """recs: [(scope, rec)]"""
    from .hakudo_web import per_piece
    from .estimate import _csv_quote
    by: dict = {}
    total = 0
    for scope, rec in recs:
        grade = _g(rec, "material", "grade")
        if not grade:
            continue
        total += 1
        g = by.setdefault(grade, {"grade": grade, "count": 0, "hakudo": [], "user": [], "pairs": [], "names": {}})
        g["count"] += 1
        dens = est.cat.density(grade)
        em = _g(rec, "estimate", "material", default={}) or {}
        kg = em.get("stock_kg")
        rid = rec.get("id") or _g(rec, "header", "drawing_no") or ""
        dno = _g(rec, "header", "drawing_no") or rid
        seen = set()
        for k, w in ((_g(rec, "material_quote_web", "hakudo", "items", default={}) or {}).items()):
            y = per_piece(w)
            x = size_kg(w.get("size"), dens) or (kg if k == _g(rec, "material_quote_web", "hakudo", "confirmed") else None)
            if y and x:
                g["hakudo"].append({"x": round(x, 4), "y": round(y), "id": rid, "dno": dno, "src": "Web" + ("" if w.get("logged_in") else "(お試し)"),
                                    "size": w.get("size"), "code": w.get("code")})
                seen.add(round(y))
                if w.get("code"):
                    g["names"][w["code"]] = w.get("product_name") or g["names"].get(w["code"]) or ""
        r = _g(rec, "material_quote_result", "hakudo")
        if isinstance(r, dict):
            c = _csv_quote("hakudo", r)
            x = size_kg(r.get("size"), dens) or kg
            if c and x and c["yen"] not in seen:
                g["hakudo"].append({"x": round(x, 4), "y": c["yen"], "id": rid, "dno": dno, "src": "CSV", "size": r.get("size"), "code": r.get("code")})
        # ユーザー曲線: 最終採用した材料費
        y = em.get("yen_per_piece")
        final = bool(em.get("override"))          # 2026-10-30 ユーザー指示: ユーザーが入力した材料費だけ(白銅・解析の値は入れない)
        if final and y and kg:
            g["user"].append({"x": round(kg, 4), "y": round(y), "id": rid, "dno": dno, "src": em.get("source") or ""})
        # 補正案: 解析の計算値 → 白銅の見積
        qa = em.get("quote_available") or {}
        calc = em.get("calc_yen_per_piece")
        if calc and qa.get("yen"):
            g["pairs"].append({"x": round(calc), "y": round(qa["yen"]), "id": rid, "dno": dno})
    return {"total": total, "by": by}


def build(recs: list, est, corr: dict) -> dict:
    d = collect(recs, est)
    tabs = []
    for grade, g in sorted(d["by"].items(), key=lambda kv: -kv[1]["count"]):
        share = g["count"] / d["total"] if d["total"] else 0
        if share <= MIN_SHARE:
            continue
        pf = fit(g["pairs"])
        prop = None
        if pf and pf["a"] > 0:
            ys = sorted(p["y"] for p in g["pairs"])
            prop = {"k": round(pf["a"], 3), "fixed": round(pf["b"]), "min": int(ys[0]), "n": pf["n"], "r2": pf["r2"]}
        tabs.append({"grade": grade, "count": g["count"], "share": round(share, 4),
                     "hakudo": g["hakudo"], "user": g["user"], "pairs": g["pairs"],
                     "fit_hakudo": fit(g["hakudo"]), "fit_user": fit(g["user"]), "proposal": prop,
                     "current": {"k": float((corr.get("by_material") or {}).get(grade, 1.0)),
                                 "fixed": float((corr.get("by_material_fixed") or {}).get(grade, 0) or 0),
                                 "min": float((corr.get("by_material_min") or {}).get(grade, 0) or 0)}})
    return {"total": d["total"], "tabs": tabs, "min_fit": MIN_FIT, "min_share": MIN_SHARE}


def cached(load_recs, est, corr: dict, ttl: float = 60) -> dict:
    if _cache["val"] is None or time.time() - _cache["at"] > ttl:
        _cache.update({"val": build(load_recs(), est, corr), "at": time.time()})
    return _cache["val"]


def invalidate() -> None:
    _cache["val"] = None
