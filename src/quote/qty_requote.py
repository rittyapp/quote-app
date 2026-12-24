"""図面の数量を変えた時の、白銅・シンクスの見積の取り直し(2026-12-24 ユーザー指示)

「数量変更は材料見積もりに影響します。再見積もりしますか?」に
- はい   → 新しい数量で取り直す。取れるまでは前の値段を「更新中」の色で出し、材料費にもそれを使う
- いいえ → 前の数量の時の値段のまま(自動の見積も、前の数量で考える)
聞くのは、設定 → 連携アカウント で数量を「図面の数量」にしている材料屋の値段がある時だけ。

rec["material_qty"] = {"used": 値段が取れている数量, "to": 新しい数量, "update": はい/いいえ, "sups": 取り直す材料屋, "at"}"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

FIELD = "material_qty"
SUPS = ("hakudo", "shinx")


def num(v) -> Optional[int]:
    try:
        q = int(float(str(v).replace(",", "")))
    except (TypeError, ValueError):
        return None
    return q if 1 <= q <= 9999 else None


def header_qty(rec: dict) -> Optional[int]:
    return num((rec.get("header") or {}).get("quantity"))


def effective(rec: dict) -> Optional[int]:
    """見積に使う図面の数量。「いいえ」の時は前の数量"""
    f = rec.get(FIELD) or {}
    return f["used"] if f.get("used") and not f.get("update") else header_qty(rec)


def wants(rec: dict, sup: str) -> bool:
    """「はい」で、まだ新しい数量の値段(か、取れなかった結果)が無い材料屋"""
    f = rec.get(FIELD) or {}
    return bool(f.get("update")) and sup in (f.get("sups") or []) and header_qty(rec) != f.get("used")


def _by_drawing(rec: dict, sup: str) -> bool:
    """その材料屋の数量が、図面の数量で決まるか"""
    pk = (rec.get("material_pick") or {}).get(sup) or {}
    if sup == "shinx":
        from .shinx_auto import settings
        return settings().get("qty_mode") == "drawing" and not pk.get("proc")
    from .material_quote import config
    return (config().get(sup) or {}).get("qty_mode") == "drawing" and pk.get("qty") in (None, "")


def affected(rec: dict) -> list:
    """数量を変えると値段が変わる材料屋(今、Web見積の値段がある物)"""
    from . import multi
    web = rec.get("material_quote_web") or {}
    has = lambda s: any(i.get("ok") for i in ((web.get(s) or {}).get("items") or {}).values()) and (bool((web.get(s) or {}).get("confirmed")) or bool(multi.parts(rec)))   # noqa: E731
    return [s for s in SUPS if has(s) and _by_drawing(rec, s)]


def _base(rec: dict) -> Optional[int]:
    """今の値段の数量"""
    f = rec.get(FIELD) or {}
    if not f:
        return header_qty(rec)
    return f["used"] if not f.get("update") or any(stale(rec, s) for s in f.get("sups") or []) else f.get("to")


def plan(rec: dict, new) -> dict:
    """聞くかどうか {"need": 何かする, "ask": 聞く, "sups": [...], "from", "to"}"""
    if new in (None, ""):
        new = (rec.get("list_edit_orig") or {}).get("qty", header_qty(rec))
    to, old, sups = num(new), _base(rec), affected(rec)
    if not to or not old or not sups:
        return {"need": False}
    if to == old:                                            # 値段が取れている数量に戻す時は、聞かずに元の値段へ
        return {"need": bool(rec.get(FIELD)), "ask": False, "to": to, "from": old}
    from .estimate import _sup_label
    return {"need": True, "ask": True, "sups": [_sup_label(s) for s in sups], "from": old, "to": to}


def put(rec: dict, new, update: bool) -> None:
    """数量を保存する前に呼ぶ(数量そのものは変えない)"""
    p = plan(rec, new)
    if not p["need"]:
        return
    if p["to"] == p["from"]:
        rec.pop(FIELD, None)
    else:
        rec[FIELD] = {"used": p["from"], "to": p["to"], "update": bool(update), "sups": affected(rec), "at": datetime.now().isoformat(timespec="seconds")}
    _align({**rec, "header": {**(rec.get("header") or {}), "quantity": p["to"]}})


def _align(rec: dict) -> None:
    """その数量の値段を前に取ってあれば、取り直さずにそれを使う(確定の印だけ付け替える)"""
    from . import multi
    from .hakudo_web import key
    from .material_quote import choice
    from .shinx_auto import cond
    if multi.parts(rec):
        return
    web = rec.get("material_quote_web") or {}
    for s in SUPS:
        w = web.get(s) or {}
        if not w.get("items") or not _by_drawing(rec, s):
            continue
        if s == "shinx":
            k = cond(rec).get("key")
        else:
            old = str(w.get("confirmed") or "").split("|")
            ch = choice(rec, s)
            k = "|".join(old[:3] + [str(effective(rec))]) if len(old) == 4 else key(ch.get("code"), ch.get("process_code"), ch.get("size"), ch.get("qty"))
        if (w["items"].get(k) or {}).get("ok"):
            w["confirmed"] = k


def stale(rec: dict, sup: str) -> bool:
    """「更新中」= 取り直すと決めて、まだ新しい数量の値段も「取れず」も無い"""
    if not wants(rec, sup):
        return False
    from . import multi
    if multi.parts(rec):
        return bool(multi.missing(rec, sup)[0])
    w = (rec.get("material_quote_web") or {}).get(sup) or {}
    if sup == "shinx":
        from .shinx_auto import cond
        c = cond(rec)
        return bool(c.get("ok") and w.get("confirmed") and w["confirmed"] != c["key"])
    from .hakudo_web import key
    from .material_quote import choice
    ch = choice(rec, sup)
    k = key(ch.get("code"), ch.get("process_code"), ch.get("size"), ch.get("qty"))
    return ch.get("status") == "ok" and bool(w.get("confirmed")) and not ((w.get("items") or {}).get(k) or {}).get("ok") and (w.get("auto_fail") or {}).get("key") != k


def view(rec: dict) -> Optional[dict]:
    """一覧用"""
    f = rec.get(FIELD) or {}
    return {k: f.get(k) for k in ("used", "to", "update")} if f and header_qty(rec) != f.get("used") else None
