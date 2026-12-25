r"""白銅の Web 見積を、アプリが裏で1件ずつ自動で取る(2026-10-30 ユーザー指示 B案)。

対象: 解析済み・見積対象・【2】【3】の図面で、
  - 人が材料費を入れていない(adjust.material_yen が空)
  - 白銅の回答が無い(見積もり確定の CSV の単価も、今の条件の Web 見積も無い)
  - 材料候補(人の値 > 薄板の決まり > AI > アプリの当てはめ)で白銅の商品・加工(半角2桁)・寸法・員数が決まっている
  - 同じ条件で前に「取れなかった」ことが無い(material_quote_web.hakudo.auto_fail。条件が変われば、また対象)
取れた物は図面詳細の「取得」と同じように material_quote_web に入り、材料費に反映される(白銅アイコン)。
白銅に接続できない時は失敗にせず、しばらく休んでから続ける。速さは求めない(1件ごとに interval_sec 休む)。
"""
from __future__ import annotations

import re
import threading
import time
from datetime import datetime
from typing import Optional

SUP = "hakudo"
_WAKE = threading.Event()                     # 数量を変えた時の取り直しは、待たずに始める(2026-12-24)
_STATE = {"hold": None, "same_err": "", "same_n": 0, "running": False, "last": None, "last_at": None, "pause_until": 0.0, "status": None, "status_at": 0.0}


def config() -> dict:
    from .material_quote import config as mcfg
    c = (mcfg().get(SUP) or {}).get("auto_quote") or {}
    from .stock import no_suppliers            # 「白銅・シンクスを使わない」会社では、取りに行かない(2026-12-25)
    return {"enabled": c.get("enabled", True) and not no_suppliers(), "interval_sec": float(c.get("interval_sec", 20)), "retry_min": float(c.get("retry_min", 15))}


def _state_of(rec: dict) -> tuple:
    """(状態, key, choice)  状態: done / user / skip / nocond / fail / todo
    nocond = 解析済みの図面なのに白銅に頼む条件(材質コード・加工・サイズ・数量)がそろわない(2026-11-20: 一覧では「取れず」に数える)"""
    from .material_quote import choice
    from .hakudo_web import key
    ext = rec.get("extraction") or {}
    if ext.get("status") in (None, "TODO", "SKIP") or rec.get("quote_target") is False:
        return "skip", "", {}
    if rec.get("page_kind") not in (None, "drawing", "assembly_drawing"):
        return "skip", "", {}
    from .qty_requote import wants
    again = wants(rec, SUP)                          # 数量を変えて「再見積もりする」を選んだ図面
    if (rec.get("adjust") or {}).get("material_yen") not in (None, "") and not again:
        return "user", "", {}
    if (rec.get("material_quote_result") or {}).get(SUP) and not again:
        return "done", "", {}
    from . import multi
    if multi.parts(rec):                             # 材料が2つ以上: まだの材料を1つずつ
        todo, ng, n = multi.missing(rec, SUP)
        if todo:
            return "todo", todo[0]["key"], {**todo[0]["ch"], "part": True}
        return ("fail" if ng else "done") if n else "nocond", "", {}
    ch = choice(rec, SUP)
    if ch.get("status") != "ok" or not ch.get("code") or not ch.get("size") or not ch.get("qty") \
            or not re.fullmatch(r"[A-Z0-9]{2}", str(ch.get("process_code") or "")):
        return "nocond", "", ch
    k = key(ch.get("code"), ch.get("process_code"), ch.get("size"), ch.get("qty"))
    web = (rec.get("material_quote_web") or {}).get(SUP) or {}
    w = (web.get("items") or {}).get(k)
    if w and w.get("ok"):
        return "done", k, ch
    if (web.get("auto_fail") or {}).get("key") == k:
        return "fail", k, ch
    return "todo", k, ch


def status(force: bool = False) -> dict:
    """進み具合(画面用。重いので60秒は前の結果)"""
    if not force and _STATE["status"] and time.time() - _STATE["status_at"] < 60:
        return {**_STATE["status"], "running": _STATE["running"], "last": _STATE["last"], "last_at": _STATE["last_at"],
                "paused": _STATE["pause_until"] > time.time() or bool(_STATE["hold"]), "hold": _STATE["hold"], "enabled": config()["enabled"]}
    from . import store
    n = {"done": 0, "todo": 0, "fail": 0, "user": 0, "skip": 0, "nocond": 0, "web_fail": 0}
    ids = {"todo_ids": [], "fail_ids": []}        # 一覧で「残り」「取れず」を押すと、この図面だけ出す(2026-10-30)
    for p, rec in store.load_many(store.iter_json("all"), cached=True):
        st = _state_of(rec)[0]
        n[st] += 1
        if st == "todo":
            ids["todo_ids"].append(rec.get("id") or p.stem)
        elif st in ("fail", "nocond"):            # 2026-11-20 ユーザー指示: 白銅の見積が付いていない図面は全部「取れず」(条件がそろわない物も。累計)
            ids["fail_ids"].append(rec.get("id") or p.stem)
    n["web_fail"] = n["fail"]                     # 白銅の Web で取れなかった数(内訳)
    n["fail"] = n["web_fail"] + n["nocond"]
    n.update(ids)
    _STATE.update(status=n, status_at=time.time())
    return {**n, "running": _STATE["running"], "last": _STATE["last"], "last_at": _STATE["last_at"],
            "paused": _STATE["pause_until"] > time.time() or bool(_STATE["hold"]), "hold": _STATE["hold"], "enabled": config()["enabled"]}


def _next() -> Optional[tuple]:
    from . import store
    from .qty_requote import wants
    first = None
    for p, rec in store.load_many(store.iter_json("all"), cached=True):
        st, k, ch = _state_of(rec)
        if st == "todo":
            if wants(rec, SUP):                      # 数量を変えた図面を先に
                return p, k, ch
            first = first or (p, k, ch)
    return first


def run_one(est_fn, lock, hw) -> Optional[dict]:
    """1件だけ取る。対象が無ければ None"""
    from . import store
    from . import multi as multi_mod
    from .hakudo_web import key
    from .material_quote import config as mcfg, brief
    from .qty_requote import wants
    nx = _next()
    if not nx:
        return None
    p, k, ch = nx
    res = hw.quote(ch["code"], ch["process_code"], ch["size"], ch["qty"], mcfg().get(SUP) or {})   # 白銅とのやりとり(LOCK の外)
    tried = [(ch["code"], ch["process_code"], ch["size"], res)]          # 取れなかった条件は材料候補の下に履歴で出す(2026-11-16)
    got_k = k
    if not res.get("ok") and "接続できませんでした" not in str(res.get("error")):
        for alt in ch.get("alts") or []:                 # 太くて短い丸物: 円形レーザー → ほかの円形加工 → 丸棒 の順(2026-11-16)
            r2 = hw.quote(alt["code"], alt["process_code"], alt["size"], ch["qty"], mcfg().get(SUP) or {})
            tried.append((alt["code"], alt["process_code"], alt["size"], r2))
            if "接続できませんでした" in str(r2.get("error")):
                break
            if r2.get("ok"):
                res = r2
                got_k = key(alt["code"], alt["process_code"], alt["size"], ch["qty"])
                print(f"白銅自動見積 {alt['code']} {alt['process_code']} {alt['size']} で取れました(前の条件は取れず)")
                break
    if not res.get("ok") and not res.get("messages") and "接続できませんでした" not in str(res.get("error")):
        for alt in _alts(ch, mcfg().get(SUP) or {}):          # 在庫なし等で取れない時は、薄い物を10mmで(棒の CB→KK は choice 側で済み。2026-10-30)
            r2 = hw.quote(ch["code"], ch["process_code"], alt, ch["qty"], mcfg().get(SUP) or {})
            if r2.get("ok"):
                res = {**r2, "size_asked": ch["size"]}
                print(f"白銅自動見積 サイズを {ch['size']} → {alt} に上げて取れました")
                break
    if not res.get("ok") and brief(res.get("error")) in ("在庫なし", "ネット見積不可"):     # 在庫なし・規格に無い → 径を1mmずつ上げて試す(大は小を兼ねる。+5mmまで。2026-11-17 ユーザー指示)
        for alt_sz in _grow(ch, mcfg().get(SUP) or {}):
            r2 = hw.quote(ch["code"], ch["process_code"], alt_sz, ch["qty"], mcfg().get(SUP) or {})
            tried.append((ch["code"], ch["process_code"], alt_sz, r2))
            if "接続できませんでした" in str(r2.get("error")):
                break
            if r2.get("ok"):
                res = {**r2, "size_asked": ch["size"]}
                got_k = key(ch["code"], ch["process_code"], alt_sz, ch["qty"])
                print(f"白銅自動見積 サイズを {ch['size']} → {alt_sz} に上げて取れました(前の大きさは取れず)")
                break
    now = datetime.now().isoformat(timespec="seconds")
    dn0 = (store.load(p).get("header") or {}).get("drawing_no") or p.stem
    if not res.get("ok") and not res.get("messages"):   # 白銅の画面の入力エラー(MSGS…。図面ごとの条件の問題)は数えない。サーバー側・接続のエラーが同じで3回続いたら、アプリの再起動まで保留
        err = re.sub(r"\d+", "#", str(res.get("error") or ""))[:80]
        _STATE["same_n"] = _STATE["same_n"] + 1 if err == _STATE["same_err"] else 1
        _STATE["same_err"] = err
        if _STATE["same_n"] >= 3:
            _STATE["hold"] = f"同じエラーが3回続いたので、アプリを再起動するまで保留: {res.get('error')}"
            print(f"白銅自動見積 {dn0} NG … {_short(res.get('error'))} → 同じエラーが3回続いたので、再起動するまで止めます")
            _STATE.update(last=_STATE["hold"], last_at=now, status_at=0.0)
            return res
    else:
        _STATE.update(same_err="", same_n=0)
    if not res.get("ok") and "接続できませんでした" in str(res.get("error")):
        _STATE["pause_until"] = time.time() + config()["retry_min"] * 60     # 白銅につながらない → 失敗にせず休む
        print(f"白銅自動見積 {dn0} 保留 … 白銅につながりません({config()['retry_min']:g}分休みます)")
        _STATE.update(last=f"白銅に接続できないので休止中: {res.get('error')}", last_at=now)
        return res
    with lock:
        rec = store.load(p)
        web = rec.setdefault("material_quote_web", {}).setdefault(SUP, {})
        from .material_quote import note_fail
        for c_, p_, s_, r_ in tried:
            if not r_.get("ok") and r_ is not res:
                note_fail(rec, SUP, c_, p_, s_, ch["qty"], r_.get("error"), "自動")
        if not res.get("ok"):
            note_fail(rec, SUP, tried[0][0], tried[0][1], tried[0][2], ch["qty"], res.get("error"), "自動")
        if ch.get("part"):
            multi_mod.put(rec, SUP, k, res, got_k)
            if res.get("ok") or wants(rec, SUP):
                rec = est_fn().apply(rec)
        elif res.get("ok"):
            items = web.setdefault("items", {})
            items[got_k] = {**res, "auto": True}
            web["confirmed"] = got_k
            web.pop("auto_fail", None)
            if len(items) > 20:
                for kk in sorted(items, key=lambda x: items[x].get("at") or "")[:len(items) - 20]:
                    items.pop(kk, None)
            rec = est_fn().apply(rec)
        else:
            web["auto_fail"] = {"key": k, "error": res.get("error"), "brief": _short(res.get("error")), "at": now}
            if wants(rec, SUP):                      # 新しい数量では取れなかった: 前の数量の値段をやめる
                rec = est_fn().apply(rec)
        store.save(p, rec)
    try:
        from . import material_curves
        material_curves.invalidate()
    except Exception:  # noqa: BLE001
        pass
    dn = (rec.get("header") or {}).get("drawing_no") or p.stem
    if res.get("ok"):
        my = ((rec.get("estimate") or {}).get("material") or {}).get("yen_per_piece")
        gc, gp, gs = got_k.split("|")[:3]
        print(f"白銅自動見積 {dn} OK … {gc} {gp} {gs} ×{ch['qty']} = {res.get('unit_price')}円/{res.get('unit_name') or ''}"
              + (f" → 材料費 {my}円/個" if my is not None else ""))
    else:
        print(f"白銅自動見積 {dn} NG … {_short(res.get('error'))}({ch['code']} {ch['process_code']} {ch['size']})")
    _STATE.update(last=f"{dn}: " + (f"{res.get('unit_price')}円/{res.get('unit_name') or ''} ×{res.get('qty')}" if res.get("ok") else f"取れず({_short(res.get('error'))} {ch['code']} {ch['process_code']} {ch['size']})"),
                  last_at=now, status_at=0.0)
    return res


def run_multi(p, est_fn, lock, hw) -> str:
    """材料が2つ以上の図面を、今すぐ全部の材料で取る(図面詳細の「値段を取る」)"""
    from . import multi, store
    from .material_quote import config as mcfg
    n = ok = 0
    for c in multi.missing(store.load(p), SUP)[0]:
        ch, res = c["ch"], {}
        for a in [ch] + list(ch.get("alts") or []):
            res = hw.quote(a["code"], a["process_code"], a["size"], ch["qty"], mcfg().get(SUP) or {})
            if res.get("ok") or "接続できませんでした" in str(res.get("error")):
                break
        n += 1
        if not res.get("ok") and "接続できませんでした" in str(res.get("error")):
            return "白銅につながりませんでした"
        with lock:
            rec = store.load(p)
            from .hakudo_web import key
            multi.put(rec, SUP, c["key"], res, key(a["code"], a["process_code"], a["size"], ch["qty"]) if res.get("ok") else None)
            store.save(p, est_fn().apply(rec))
        ok += bool(res.get("ok"))
    return f"{ok}/{n}つ取れました" if n else "取れる材料は、もう取れています"


def _alts(ch: dict, cfg: dict) -> list:
    """取れなかった時に試す別サイズ。径・板厚が min_size(10mm)未満なら、それを 10mm にして試す"""
    ms = float(((cfg.get("auto") or {}).get("retry_min_size")) or 0)
    parts = str(ch.get("size") or "").lower().replace("×", "x").split("x")
    try:
        v = [float(x) for x in parts]
    except ValueError:
        return []
    if not ms or not v or v[0] >= ms - 1e-9:
        return []
    return ["x".join([f"{ms:g}"] + parts[1:])]


def resume() -> dict:
    """保留(同じエラーが3回)を解いて、自動見積を再開する(一覧の「白銅再開」ボタン)"""
    _STATE.update(hold=None, same_err="", same_n=0, pause_until=0.0, status_at=0.0)
    print("白銅自動見積を再開しました(白銅再開ボタン)")
    return status(True)


def _short(err) -> str:
    from .material_quote import brief
    return brief(err)


def loop(est_fn, lock, hw_fn) -> None:
    """アプリの裏で回す。対象が無い時は5分休む"""
    time.sleep(60)
    while True:
        try:
            c = config()
            if not c["enabled"] or _STATE["hold"] or _STATE["pause_until"] > time.time():
                time.sleep(60)
                continue
            _STATE["running"] = True
            r = run_one(est_fn, lock, hw_fn())
            _STATE["running"] = False
            _WAKE.wait(300 if r is None else c["interval_sec"])
            _WAKE.clear()
        except Exception as ex:  # noqa: BLE001
            _STATE.update(running=False, last=f"自動見積の失敗: {type(ex).__name__}: {ex}", last_at=datetime.now().isoformat(timespec="seconds"))
            time.sleep(120)


_CIRCLE_PC = {"ML", "ME", "MM", "MA", "MR", "MK", "MJ"}


def _grow(ch: dict, cfg: dict) -> list:
    """在庫なし・ネット見積不可の時に試す、1mmずつ大きいサイズ(最大 retry_grow.max_mm まで)。
    丸棒(径x長さ)は径、円形加工の板(厚さx直径)は直径を上げる。板(3つの寸法)はしない"""
    g = (cfg.get("auto") or {}).get("retry_grow") or {}
    n = int(g.get("max_mm") if g.get("max_mm") is not None else 5)
    parts = str(ch.get("size") or "").lower().replace("×", "x").split("x")
    try:
        v = [float(x) for x in parts]
    except ValueError:
        return []
    if len(v) != 2 or n <= 0:
        return []
    i = 1 if str(ch.get("process_code") or "").upper() in _CIRCLE_PC else 0
    out = []
    for d in range(1, n + 1):
        w = list(v)
        w[i] = v[i] + d
        out.append("x".join(f"{x:g}" for x in w))
    return out
