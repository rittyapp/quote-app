"""材料屋DB — 材料屋さん(松本商店・白銅・シンクス・プレートワークス…)の実際の見積単価を貯めて、
材料価格のルール(materials.yaml / supply_forms.yaml / material_pricing.yaml)を実績で育てる。

方針(ユーザー 2026-10-22): 最初のルールは精度が低い前提。新しい実績をどんどん積み上げて、ルールを実績に寄せていく。
  - DBは足していくだけ(古い行は消さない)。読み違いが分かった行は status: wrong と理由を書く(行は残す)
  - 新しい行の項目は増えてよい(過去の行と互換でなくてよい)。読む側は無い項目を None として扱う

データの出どころ(どちらも読み取り・入力AIが作る。統括AIのこのコードは読むだけ):
  1. db/material_prices.jsonl  … 目視で確認した行(verified)。1行=1明細
  2. market/records.jsonl       … 買値OCRの自動抽出のうち、材料商社の行と「切板+フライス/研磨」の行(unverified)

1行の形(新しい項目は足してよい):
  {"date": "2024-01-09", "supplier": "松本商店", "supplier_kind": "材料屋", "grade": "S50C", "grade_raw": "S50C",
   "finish": "6F", "sizes_mm": [15, 130, 240], "qty": 16, "unit_price": 2600,
   "source": "サンプル図面（＠買値）/20240109141032033.pdf p1", "status": "verified", "note": ""}
  finish: CUT(切板のみ)/ 2F / 4F / 6F / 6F+TG(6F+厚み研磨)/ 4F2G / 6G / ROUND(丸棒切断)… supply_forms.yaml の対応は FINISH_TO_FORM
"""
from __future__ import annotations

import csv
import json
import math
import re
import statistics
from pathlib import Path
from typing import Iterable, Optional

ROOT = Path(__file__).resolve().parents[2]
DB = ROOT / "db" / "material_prices.jsonl"
MARKET = ROOT / "market" / "records.jsonl"

FINISH_TO_FORM = {"CUT": "HOT_CUT", "2F": "HOT_2F", "4F": "HOT_4F", "6F": "HOT_6F", "6F+TG": "GRIND_4F2G",
                  "4F2G": "GRIND_4F2G", "4F2RG": "GRIND_4F2RG", "6G": "GRIND_6G"}
_RAW_FINISH = [(r"6面|6F|６Ｆ", "6F"), (r"4側面|4F|４Ｆ", "4F"), (r"2面|2F|上下", "2F"), (r"研磨|研削", "G"), (r"切板|切断", "CUT")]


def finish_of(text: str) -> Optional[str]:
    t = str(text or "")
    found = [code for pat, code in _RAW_FINISH if re.search(pat, t)]
    if "6F" in found and "G" in found:
        return "6F+TG"
    for c in ("6F", "4F", "2F"):
        if c in found:
            return c
    return "CUT" if "CUT" in found else None


def load(include_market: bool = True) -> list[dict]:
    rows: list[dict] = []
    if DB.exists():
        for i, line in enumerate(DB.read_text(encoding="utf-8-sig").splitlines()):
            if line.strip():
                r = json.loads(line)
                r.setdefault("id", f"db:{i + 1}")
                r.setdefault("status", "verified")
                rows.append(r)
    if include_market and MARKET.exists():
        # ユーザーが「仕入れ見積もり」画面で直した値(ユーザー値)を重ねてから使う。除外した行は使わない
        from .supplier_quotes import load_edits, merge_page
        raw = [json.loads(l) for l in MARKET.read_text(encoding="utf-8-sig").splitlines() if l.strip()]
        eds = load_edits()
        pages: dict = {}
        for m in raw:
            pages.setdefault((m.get("source_file"), int(m.get("page") or 1)), []).append(m)
        merged = []
        for (f, pg), rs in pages.items():
            if any(e.get("file") == f and int(e.get("page") or 1) == pg for e in eds):
                merged += [r for r in merge_page(f, pg, rs, {}, eds)["records"] if not r["_deleted"]]
            else:
                merged += rs
        for i, m in enumerate(merged):
            procs = set(m.get("processes") or [])
            if not m.get("unit_price") or len(m.get("sizes_mm") or []) != 3:
                continue
            is_mat_shop = m.get("supplier_main") == "材料商社"
            plain = procs and procs <= {"milling", "cutting", "grinding"} and not m.get("surface_required") and not m.get("heat_required")
            if not (is_mat_shop or (plain and m.get("material_included"))):
                continue
            rows.append({"id": f"market:{i + 1}", "date": m.get("doc_date"), "supplier": m.get("supplier_name"),
                         "supplier_kind": "材料屋" if is_mat_shop else "加工屋", "grade": m.get("grade"),
                         "grade_raw": m.get("material_raw"), "finish": finish_of(m.get("process_raw") or "") or finish_of(m.get("name") or ""),
                         "sizes_mm": m.get("sizes_mm"), "qty": m.get("qty"), "unit_price": m.get("unit_price"),
                         "source": f"{m.get('source_file')} p{m.get('page')}",
                         "status": "verified" if m.get("_user") else "unverified(OCR)",     # 人が画面で直した行は確認済み扱い
                         "checked_by": "ユーザー(仕入れ見積もり画面)" if m.get("_user") else None,
                         "flags": m.get("flags") or []})
    return rows


def model_price(est, row: dict) -> Optional[dict]:
    """今の材料ルールで同じ材料を計算する(DBの行と比べるため)。"""
    form = FINISH_TO_FORM.get(row.get("finish") or "")
    if not form or not row.get("grade") or len(row.get("sizes_mm") or []) != 3:
        return None
    rec = {"material": {"grade": row["grade"], "supply_code": form}, "process_main": "mill",
           "dimensions": {"finished_sizes": sorted(float(x) for x in row["sizes_mm"])}}
    rs: list[str] = []
    m = est.material_cost(rec, rs)
    if m.get("yen_per_piece") is None:
        return None
    return m


def compare(est, rows: Optional[list[dict]] = None) -> list[dict]:
    out = []
    for r in rows if rows is not None else load():
        if r.get("status") == "wrong":
            continue
        m = model_price(est, r)
        if not m:
            continue
        ratio = r["unit_price"] / m["yen_per_piece"] if m["yen_per_piece"] else None
        out.append({**r, "model": m["yen_per_piece"], "kg": m.get("stock_kg"), "mill_dm2": m.get("mill_dm2"),
                    "material_part": round(m["stock_kg"] * m["base_yen_per_kg"] * m["k1"] * m["k2"] * m["k3"]) if m.get("stock_kg") else None,
                    "ratio": round(ratio, 2) if ratio else None})
    return out


def suggest(cmp_rows: list[dict]) -> dict:
    """実績から フライス賃 = a×面積(dm²) + b(円/個) の a,b を最小二乗で提案(確認済みの2F/4F/6Fの行だけ)。決めるのは人。"""
    pts = [(r["mill_dm2"], r["unit_price"] - (r["material_part"] or 0)) for r in cmp_rows
           if r.get("status") == "verified" and r.get("finish") in ("2F", "4F", "6F") and r.get("mill_dm2")]
    n = len(pts)
    if n == 0:
        return {"mill_fee_yen_per_dm2": None, "per_piece": None, "n": 0}
    if n == 1 or len({round(x, 3) for x, _ in pts}) == 1:
        return {"mill_fee_yen_per_dm2": round(statistics.median(y / x for x, y in pts)), "per_piece": 0, "n": n}
    mx, my = sum(x for x, _ in pts) / n, sum(y for _, y in pts) / n
    a = sum((x - mx) * (y - my) for x, y in pts) / sum((x - mx) ** 2 for x, _ in pts)
    return {"mill_fee_yen_per_dm2": round(a), "per_piece": round(my - a * mx), "n": n}


def nearest(est, grade: Optional[str], finish: Optional[str], sizes: list[float], rows: Optional[list[dict]] = None,
            top: int = 5) -> list[dict]:
    """見積中の材料に近い材料屋の実績(同じ材質系統・同じ仕上げを優先、大きさが近い順)。"""
    from .similar import family
    if len(sizes or []) != 3:
        return []
    s0 = sorted(float(x) for x in sizes)
    scored = []
    for r in rows if rows is not None else load():
        if r.get("status") == "wrong" or len(r.get("sizes_mm") or []) != 3:
            continue
        s1 = sorted(float(x) for x in r["sizes_mm"])
        d = sum(abs(math.log(max(a, .1) / max(b, .1))) for a, b in zip(s0, s1)) / 3
        sc = math.exp(-d) * (1.0 if family(r.get("grade")) == family(grade) else 0.4) * (1.0 if r.get("finish") == finish else 0.6) \
            * (1.0 if r.get("status") == "verified" else 0.8)
        scored.append((sc, r))
    scored.sort(key=lambda x: -x[0])
    return [{**r, "score": round(100 * s)} for s, r in scored[:top]]
