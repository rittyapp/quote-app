"""この図面をロック(2026-12-22 ユーザー指示): 全体の値を変えても、この図面の見積は変わらない。見積書を出力した図面は自動でロックする。

adjust.unit_lock = {"at", "by": "人" / "見積書の出力", "quote_no", "basis": 控えの番号, "hash": 図面側の値の印}
- 図面側の値が前と同じ間は、計算し直さず今の計算結果をそのまま使う(チャージ・時間・粗利率・補正値・材料単価・見積ルール・アプリの版が変わっても同じ)。
- ロック中にこの図面の値(数量・この図面だけの時間など)を人が直した時は、その分だけ計算し直す。全体の値はロックした時の物を使う。
- ロックした時の全体の値は db/price_locks/<番号>.yaml。中身が同じなら1つを使い回す。
前の版(2026-12-21)のロックは時間だけを留めていた(keys)。次に計算した時にこの形にする。"""
from __future__ import annotations

import copy
import hashlib
import json
import threading
from datetime import datetime
from typing import Optional

import yaml

from .paths import DATA

DIR = DATA / "db" / "price_locks"
# 計算に効かない物・計算結果。ここに無い項目が変わったら計算し直す
SKIP = {"material_quote_web", "material_quote_result", "material_quote_history", "material_quotes", "ai_conflicts", "quality", "category",
        "skip_reason", "reanalyze_history", "estimate", "weights", "pricing", "process_steps", "material_pricing", "provenance", "adjust_history",
        "fact_edits", "actual", "quotes", "sourcing", "selected", "techs_input", "techs_input_history", "check", "extraction", "notes", "reuse", "preread", "dimcheck"}
SKIP_ADJ = {"unit_lock", "remark", "note", "decided", "selected"}
_mem: dict = {}
_mlock = threading.Lock()


def of(rec: dict) -> Optional[dict]:
    lk = (rec.get("adjust") or {}).get("unit_lock")
    return lk if isinstance(lk, dict) and lk else None


def _norm(v):
    if isinstance(v, dict):
        return {str(k): n for k, x in v.items() if (n := _norm(x)) not in (None, "", {}, [])}
    if isinstance(v, (list, tuple)):
        return [_norm(x) for x in v]
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def input_hash(rec: dict) -> str:
    body = {k: v for k, v in rec.items() if k not in SKIP}
    adj = {k: v for k, v in (rec.get("adjust") or {}).items() if k not in SKIP_ADJ}
    if adj.get("drawing_factor") in (1, 1.0):
        adj.pop("drawing_factor")
    body["adjust"] = adj
    try:
        from .buy_quotes import pick_of
        body["_buy_pick"] = pick_of(rec.get("id") or "")
    except Exception:  # noqa: BLE001
        pass
    return hashlib.sha1(json.dumps(_norm(body), ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


def frozen(rec: dict) -> bool:
    """ロック中で、図面側の値も前と同じ(計算し直さない)"""
    lk = of(rec)
    e = rec.get("estimate") or {}
    return bool(lk and lk.get("basis") and lk.get("hash") and e.get("unit_price") is not None and lk["hash"] == input_hash(rec))


def kept(rec: dict) -> dict:
    """留めた計算結果。人が決めた値と「OK」の印だけは今の物を映す"""
    e = dict(rec["estimate"])
    e["decided"] = (rec.get("adjust") or {}).get("decided") or None
    if e.get("status") in ("OK", "NEEDS_REVIEW") and (rec.get("quality") or {}).get("user_ok"):
        e["status"] = "OK"
    elif e.get("status") == "OK" and e.get("reasons"):
        e["status"] = "NEEDS_REVIEW"
    return e


def snapshot(est) -> str:
    text = yaml.safe_dump({"rules": est.rules, "corr": est.corr or {}, "ptimes": est.ptimes or {}, **({"stock": est.stock} if getattr(est, "stock", None) else {})}, allow_unicode=True, sort_keys=True)
    sid = hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]
    p = DIR / f"{sid}.yaml"
    if not p.exists():
        DIR.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(f".{threading.get_ident()}.tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(p)
    return sid


def _load(sid: str) -> Optional[dict]:
    with _mlock:
        if sid not in _mem:
            try:
                _mem[sid] = yaml.safe_load((DIR / f"{sid}.yaml").read_text(encoding="utf-8"))
            except (OSError, yaml.YAMLError) as ex:
                print(f"ロックした時の設定の控えが読めないので、今の設定で計算します: {sid} … {ex}")
                return None
        return _mem[sid]


def estimator(est, rec: dict):
    """ロック中の図面なら、ロックした時の全体の値で計算する Estimator。それ以外はそのまま"""
    lk = of(rec)
    s = _load(lk["basis"]) if lk and lk.get("basis") else None
    if not s:
        from . import corr_book
        return corr_book.estimator(est, rec)        # 「今後の見積もりに反映」より前に解析した図面は、前の補正値(2026-12-25)
    e = copy.copy(est)
    e.rules, e.corr, e.ptimes = (copy.deepcopy(s.get(k) or {}) for k in ("rules", "corr", "ptimes"))
    e.stock = copy.deepcopy(s.get("stock") or {})
    return e


def lock(est, rec: dict, by: str = "人", quote_no: Optional[str] = None, sid: Optional[str] = None) -> bool:
    """今の計算結果のまま留める。もうロック中なら変えない(False)。計算結果が無い図面・図面ではないページは対象外"""
    lk = of(rec)
    if (lk and lk.get("basis")) or (rec.get("estimate") or {}).get("unit_price") is None:
        return False
    new = {**(lk or {}), "at": (lk or {}).get("at") or datetime.now().isoformat(timespec="seconds"), "by": by, "basis": sid or snapshot(estimator(est, rec))}
    if quote_no:
        new["quote_no"] = quote_no
    rec.setdefault("adjust", {})["unit_lock"] = new
    new["hash"] = input_hash(rec)
    return True


def unlock(rec: dict) -> bool:
    lk = of(rec)
    if not lk:
        return False
    adj = rec["adjust"]
    adj.pop("unit_lock", None)
    um = {k: v for k, v in (adj.get("unit_minutes") or {}).items() if k not in (lk.get("keys") or [])}   # 前の版のロックが留めた時間を外す
    if um:
        adj["unit_minutes"] = um
    else:
        adj.pop("unit_minutes", None)
    return True


def lock_quoted(est, files: list) -> list:
    """見積書に出した図面をロックする。戻り値: ロックできなかった図面の番号(見積書はもうできているので止めない)"""
    from concurrent.futures import ThreadPoolExecutor
    from . import corr_book, store
    try:
        sid = snapshot(est)
    except OSError as ex:
        print(f"見積書の図面をロックできませんでした(設定の控えを書けません): {ex}")
        return [i for f in files for i in f.get("ids") or []]

    def one(a):
        rid, no = a
        try:
            p = store.find(rid)
            rec = store.load(p)
            st = p.stat()
            if lock(est, rec, "見積書の出力", no, None if corr_book.era_id(rec) else sid):
                store.save(p, rec)
                store.keep_mtime(p, st)          # 中身のデータは変わっていないので、一覧の更新日は変えない
            return None
        except Exception as ex:  # noqa: BLE001
            print(f"見積書を出した図面をロックできませんでした: {rid} … {type(ex).__name__}: {ex}")
            return rid
    todo = [(i, f.get("quote_no")) for f in files for i in f.get("ids") or []]
    with ThreadPoolExecutor(8) as ex:
        return [r for r in ex.map(one, todo) if r]
