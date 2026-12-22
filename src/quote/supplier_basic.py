"""材料屋に渡す会社ごとの基本情報(お届け先・納品先など。2026-12-22 ユーザー指示)

このサーバーの db/supplier_basic.json だけに置く(GitHub に入れない・更新で上書きされない)。常駐モニター → 連携アカウント で入れる。
シンクスの分は db/shinx.json(設定 → シンクス と同じ物)"""
from __future__ import annotations

import json
import threading
import time

from .paths import CACHE, DATA

FILE = DATA / "db" / "supplier_basic.json"


def load() -> dict:
    from . import fresh
    try:
        return fresh.yaml_load(FILE, often=True) or {}        # JSON は yaml としても読める
    except Exception:  # noqa: BLE001  無い・読めない時は、何も入れていないのと同じ
        return {}


def overlay(suppliers: dict) -> dict:
    """config/material_suppliers.yaml の値に、このサーバーの値を重ねる"""
    h, c = load().get("hakudo") or {}, suppliers.get("hakudo")
    if isinstance(c, dict):
        if h.get("delivery"):
            c.setdefault("web", {})["delivery_code"] = str(h["delivery"])
        if h.get("qty"):
            c["export_qty"] = int(h["qty"])
        c["qty_mode"] = h.get("qty_mode") or "fixed"
    return suppliers


def qty(v) -> int:
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        n = 0
    if not 1 <= n <= 9999:
        raise ValueError("数量は 1〜9999 で入れてください")
    return n


def save(b: dict) -> dict:
    if b.get("supplier") == "shinx":
        from . import shinx_auto
        shinx_auto.save_settings({k: b[k] for k in ("delivery", "qty", "qty_mode", "days", "enabled") if k in b})
        if shinx_auto._ST.get("hold"):
            shinx_auto.resume()                               # 納品先の間違いで止まっていた時は、直したらすぐ続ける
    elif b.get("supplier") == "hakudo":
        d = load()
        h = d["hakudo"] = dict(d.get("hakudo") or {})
        if "delivery" in b:
            h["delivery"] = str(b.get("delivery") or "").strip()[:20]
        if "qty" in b:
            h["qty"] = qty(b["qty"])
        if "qty_mode" in b:
            h["qty_mode"] = "drawing" if b["qty_mode"] == "drawing" else "fixed"
        FILE.parent.mkdir(parents=True, exist_ok=True)
        FILE.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        from . import fresh
        fresh.forget(FILE)
        fresh._Y.pop(str(FILE), None)
    else:
        raise ValueError("材料屋が正しくありません")
    print(f"連携アカウントの基本情報を保存しました({'シンクス' if b['supplier'] == 'shinx' else '白銅'})")
    return view()


def view() -> dict:
    """今の値と、シンクスの納品先の候補(最後に控えた画面から)"""
    from . import shinx_auto, shinx_web
    s = shinx_auto.settings()
    try:
        cands = [n for _, n in shinx_web.deliveries((CACHE / "shinx_page" / f"{shinx_web.PAGE}.html").read_text(encoding="utf-8"))]
    except OSError:
        cands = []
    hit = shinx_web._pick_delivery(list(enumerate(cands)), s["delivery"]) if s["delivery"] else None
    from .material_quote import config
    h = config().get("hakudo") or {}
    return {"hakudo": {"delivery": str((h.get("web") or {}).get("delivery_code") or ""), "qty": h.get("export_qty") or 10, "qty_mode": h.get("qty_mode") or "fixed"},
            "shinx": {**{k: s[k] for k in ("delivery", "qty", "qty_mode", "days")}, "options": cands, "match": hit[1] if hit else None}}


# ---------------------------------------------------------------- すべて取り直す(2026-12-22 ユーザー指示)
NAMES = {"hakudo": "白銅", "shinx": "シンクス"}
SEC = {"hakudo": 28, "shinx": 23}                             # 1件にかかる秒数の目安(休みを入れて)
_RUN: dict = {"on": False}


def _target(rec: dict, sup: str) -> str:
    """hit = 消して取り直す / lock = 単価をロックした図面(見積書を出した物など)なので残す / none"""
    w = (rec.get("material_quote_web") or {}).get(sup) or {}
    if not (w.get("items") or w.get("auto_fail")):
        return "none"
    from . import price_lock
    if price_lock.of(rec):
        return "lock"
    if sup == "shinx":
        from . import shinx_auto
        from datetime import datetime, timedelta
        if shinx_auto._at(rec) < (datetime.now() - timedelta(days=int(shinx_auto.settings()["days"]))).isoformat():
            return "none"                                     # 対象の日数を過ぎた図面は自動で取り直さないので、消さない
    return "hit"


def reset_plan() -> dict:
    """忠告に出す件数と時間の目安"""
    from . import store
    n = {s: {"got": 0, "fail": 0, "lock": 0} for s in NAMES}
    for _, rec in store.load_many(store.iter_json("all"), cached=True):
        for s in NAMES:
            t = _target(rec, s)
            if t == "lock":
                n[s]["lock"] += 1
            elif t == "hit":
                w = rec["material_quote_web"][s]
                n[s]["got" if any(i.get("ok") for i in (w.get("items") or {}).values()) else "fail"] += 1
    return {s: {**v, "name": NAMES[s], "hours": round((v["got"] + v["fail"]) * SEC[s] / 3600, 1)} for s, v in n.items()}


def clear(rec: dict, sup: str) -> None:
    """1図面ぶん消す。人が決めた条件(材質・加工・寸法)は残し、数量だけ今の設定に合わせる"""
    (rec.get("material_quote_web") or {}).pop(sup, None)
    pk = (rec.get("material_pick") or {}).get(sup)
    if pk:
        if sup == "shinx":
            from . import shinx_auto
            from .material_quote import _drawing_qty
            st = shinx_auto.settings()
            pk["qty"] = (_drawing_qty(rec) if st.get("qty_mode") == "drawing" else None) or int(st["qty"])
        else:
            pk.pop("qty", None)
            if not any(pk.get(k) for k in ("code", "process_code", "size", "note")):
                rec["material_pick"].pop(sup, None)


def reset(sups: list, est_fn, lock) -> dict:
    sups = [s for s in NAMES if s in (sups or [])]
    if not sups:
        raise ValueError("取り直す材料屋を選んでください")
    if _RUN.get("on"):
        raise ValueError("いま消している途中です")
    _RUN.clear()
    _RUN.update(on=True, done=0, total=0, names="・".join(NAMES[s] for s in sups))
    threading.Thread(target=_reset_run, args=(sups, est_fn, lock), daemon=True).start()
    return {"started": True}


def _reset_run(sups, est_fn, lock) -> None:
    from . import hakudo_auto, shinx_auto, store
    try:
        ps = [p for p, rec in store.load_many(store.iter_json("all"), cached=True) if any(_target(rec, s) == "hit" for s in sups)]
        _RUN["total"] = len(ps)
        print(f"見積の取り直し({_RUN['names']}): {len(ps)}枚の図面から、前に取った値段を消します")
        for p in ps:
            with lock:
                try:
                    rec = store.load(p)
                except FileNotFoundError:
                    continue
                for s in sups:
                    if _target(rec, s) == "hit":
                        clear(rec, s)
                store.save(p, est_fn().apply(rec))
            _RUN["done"] += 1
            time.sleep(0.05)                                 # ほかの人の操作を待たせない
        if "hakudo" in sups:
            hakudo_auto.resume()
        if "shinx" in sups:
            shinx_auto.resume()
            shinx_auto._ST.update(cnt_at=0.0)
        _RUN["message"] = f"{_RUN['names']}の値段を {_RUN['done']}枚ぶん消しました。裏で1件ずつ取り直しています"
        print(_RUN["message"])
    except Exception as ex:  # noqa: BLE001
        _RUN["error"] = f"途中で止まりました({_RUN['done']} / {_RUN['total']}枚): {type(ex).__name__}: {ex}。もう一度押すと続きから消します"
        print(f"[!] 見積の取り直しで失敗: {_RUN['error']}")
    finally:
        _RUN["on"] = False


def reset_state() -> dict:
    return dict(_RUN)
