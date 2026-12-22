r"""材料屋への依頼を、アプリが当てはめる(2026-10-30 ユーザー指示。AIのトークンは使わない)。

1. 薄板(例: SUS304 板厚4mm以下 → 304020 + シャーリングCS固定)は、材料見積の対象にする(config の auto.thin_plate)。
2. AIが「対象なし」にした図面も、板金の曲げ・溶接以外は、カタログから「材質が合い、仕上がり以上で一番近い板厚・径」を当てはめる
   (docs/材料候補の選び方.md の 2-3 と同じ考え方。素材の寸法で切断だけ頼む)。
当てはめた行には auto=True と reason を付ける(図面詳細の「材料候補」に出る。人が入れた値が常に優先)。
"""
from __future__ import annotations

import csv
import math
import re
from typing import Optional

from .paths import DATA

_CAT: dict = {"mt": None, "rows": []}


def _catalog(cfg: dict) -> list:
    p = DATA / (cfg.get("catalog") or "")
    from . import fresh
    mt = fresh.mtime_ns(p)
    if mt is None:
        return []
    if _CAT["mt"] != mt:
        with open(p, encoding="utf-8-sig", newline="") as f:
            _CAT.update(mt=mt, rows=list(csv.DictReader(f)))
    return _CAT["rows"]


def _f(x) -> Optional[float]:
    try:
        return float(str(x).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _ceil(x: float) -> int:
    return int(math.ceil(x - 1e-9))


def _num(x: float) -> str:
    return f"{x:g}"


def _dims(rec: dict) -> dict:
    d = rec.get("dimensions") or {}
    feat = rec.get("features") or {}
    from .estimate import blank_equiv
    blank = blank_equiv(feat.get("blank_sizes_mm")) or []
    sizes = [_f(x) for x in d.get("finished_sizes") or []]
    round_ = bool(d.get("diameter_mm")) or (rec.get("material") or {}).get("shape") == "round"
    return {"round": round_, "dia": _f(d.get("diameter_mm")), "len": _f(d.get("length_mm")),
            "sizes": sorted(x for x in (blank if len(blank) == 3 and all(blank) else sizes) if x) if not round_ else []}


def _codes(menu: str) -> set:
    return set(re.findall(r"\b([A-Z][A-Z0-9])\b", re.sub(r"[^A-Z0-9,()]", " ", menu or "").replace(",", " ")))


def thin_plate(rec: dict, cfg: dict) -> Optional[dict]:
    """薄板の決まり(白銅: SUS304 4mm以下は 304020 をシャーリング固定)。当てはまる時だけ返す"""
    a = cfg.get("auto") or {}
    grade = str((rec.get("material") or {}).get("grade") or "").upper()
    dm = _dims(rec)
    if dm["round"] or len(dm["sizes"]) != 3 or not grade:
        return None
    t, w, l = dm["sizes"]
    for r in a.get("thin_plate") or []:
        if not grade.startswith(str(r.get("grade", "")).upper()) or t > float(r.get("max_t", 0)) + 1e-9:
            continue
        std = sorted(float(x) for x in a.get("thin_thickness") or [])
        ts = next((x for x in std if x >= t - 1e-9), None)
        if ts is None:
            continue
        return {"supplier": "hakudo", "status": "ok", "rank": 1, "code": str(r["code"]), "name": r.get("name"), "jis": r.get("grade"), "shape": "板",
                "process_code": r.get("process", "CS"), "process_name": r.get("process_name", "シャーリング"),
                "size": f"{_num(ts)}x{_ceil(w)}x{_ceil(l)}", "size_basis": "素材", "auto": True,
                "reason": f"薄板({r.get('grade')} 板厚{_num(r['max_t'])}mm以下)は価格メリットがシャーリングだけ → {r['code']} {r.get('name') or ''} + {r.get('process', 'CS')}(アプリが当てはめ)"}
    return None


def fit(rec: dict, cfg: dict) -> dict:
    """AIの候補が無い・対象なしの時の当てはめ。できなければ status=none と理由"""
    a = cfg.get("auto") or {}
    none = lambda why: {"supplier": "hakudo", "status": "none", "reason": why, "auto": True}   # noqa: E731
    if rec.get("process_main") in (a.get("skip_process") or ["sheet_bend", "sheet_weld"]):
        return none("板金の曲げ・溶接は白銅の材料見積の対象外")
    grade = str((rec.get("material") or {}).get("grade") or "").upper().strip()
    if not grade:
        return none("材質が読めていません")
    dm = _dims(rec)
    shape = "棒" if dm["round"] else "板"
    rows = [r for r in _catalog(cfg) if r.get("形状") == shape and str(r.get("JIS記号") or "").upper().startswith(grade)]
    if not rows:
        return none(f"材質 {grade} の{shape}が白銅のカタログCSVに無い")
    h7 = "H7" in str((rec.get("material") or {}).get("supply_code") or "").upper()
    prods = sorted({(r["商品コード"], r["商品名"]) for r in rows}, key=lambda x: ("センターレス" in x[1]) != h7)
    if dm["round"]:
        d, l = dm["dia"], dm["len"]
        if not d or not l:
            return none("径・長さが読めていません")
        for code, name in prods:
            ds = sorted((_f(r["板厚_または_直径_mm"]), r) for r in rows if r["商品コード"] == code and _f(r["板厚_または_直径_mm"]))
            hit = next(((x, r) for x, r in ds if x >= d - 1e-9), None)
            if hit:
                pc = (a.get("cut_code") or {}).get(code) or "KK"
                return {"supplier": "hakudo", "status": "ok", "rank": 1, "code": code, "name": name, "jis": hit[1].get("JIS記号"), "shape": "棒",
                        "process_code": pc, "process_name": "切断", "size": f"{_num(hit[0])}x{_ceil(l)}", "size_basis": "素材", "auto": True,
                        "reason": f"{grade} 径{_num(d)} → {name} φ{_num(hit[0])}以上で一番近い径 + 切断{pc}(アプリが当てはめ。仕上げ代は切削で)"}
        return none("径がカタログの最大を超えている")
    if len(dm["sizes"]) != 3:
        return none("板の寸法(3辺)が読めていません")
    t, w, l = dm["sizes"]
    for code, name in prods:
        ts = sorted((_f(r["板厚_または_直径_mm"]), r) for r in rows if r["商品コード"] == code and _f(r["板厚_または_直径_mm"]))
        hit = next(((x, r) for x, r in ts if x >= t - 1e-9), None)
        if hit:
            menu = _codes(hit[1].get("加工メニュー"))
            pc = (a.get("cut_code") or {}).get(code) or ("CB" if "CB" in menu else "CC" if "CC" in menu else "H")
            return {"supplier": "hakudo", "status": "ok", "rank": 1, "code": code, "name": name, "jis": hit[1].get("JIS記号"), "shape": "板",
                    "process_code": pc, "process_name": "切断", "size": f"{_num(hit[0])}x{_ceil(w)}x{_ceil(l)}", "size_basis": "素材", "auto": True,
                    "reason": f"{grade} 板厚{_num(t)} → {name} t{_num(hit[0])}(仕上がり以上で一番近い板厚) + 切断{pc}(アプリが当てはめ。仕上げ代は切削で)"}
    return none("板厚がカタログの最大を超えている")
