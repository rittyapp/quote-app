"""シンクスの見積を、白銅とは別に裏で1件ずつ自動で取る(2026-12-22 ユーザー指示)

- 対象: 解析済み・見積対象の図面で、材質がシンクスにある板とアルミの丸棒(config/shinx.yaml)
- 結果は rec["material_quote_web"]["shinx"](白銅と同じ形)。一覧の「シンクス」の列に出す。白銅より安ければ、自動で材料費に使う(2026-12-24 ユーザー指示)
- お客様注番に図番、仕向先注番に分類を入れる。取ったあとで図番・分類が変わったら、新しい番号で取り直す(2026-12-23 ユーザー指示)
- つながらない・ログインできない時は図面に「取れず」を付けず、休む/止めて知らせる"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timedelta
from typing import Optional

from . import shinx_web as sx
from .paths import DATA

SUP = "shinx"
_WAKE = threading.Event()
_ST = {"hold": None, "pause": 0.0, "last": None, "cnt": None, "cnt_at": 0.0}


def _file():
    return DATA / "db" / "shinx.json"


def settings() -> dict:
    """人が設定した値(無ければ config/shinx.yaml の defaults)"""
    d = {"enabled": True, "delivery": "", "qty": 10, "qty_mode": "fixed", "days": 60, **(sx.config().get("defaults") or {})}
    try:
        d.update({k: v for k, v in json.loads(_file().read_text(encoding="utf-8")).items() if k in d})
    except (OSError, ValueError):
        pass
    return d


def save_settings(b: dict) -> dict:
    d = settings()
    if "delivery" in b:
        d["delivery"] = str(b["delivery"] or "").strip()
        if not d["delivery"]:
            raise ValueError("納品先名を入れてください(シンクスの候補にある名前の一部)")
    for k, nm, hi in (("qty", "員数", 9999), ("days", "日数", 3650)):
        if k in b:
            try:
                d[k] = int(float(b[k]))
            except (TypeError, ValueError):
                d[k] = 0
            if not 1 <= d[k] <= hi:
                raise ValueError(f"{nm}は 1〜{hi} で入れてください")
    if "qty_mode" in b:
        d["qty_mode"] = "drawing" if b["qty_mode"] == "drawing" else "fixed"
    if "enabled" in b:
        d["enabled"] = bool(b["enabled"])
    _file().parent.mkdir(parents=True, exist_ok=True)
    _file().write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    _ST.update(cnt_at=0.0)
    return d


def notes(rec: dict) -> list:
    """シンクスの見積に残す番号 [お客様注番(図番), 仕向先注番(分類)]"""
    cat = rec.get("category") if rec.get("category") is not None else (rec.get("provenance") or {}).get("case_folder")
    return [sx.order_no((rec.get("header") or {}).get("drawing_no")), sx.order_to(cat)]


_BASE: dict = {}


def _base_file():
    return DATA / "db" / "shinx_notes.json"


def baseline() -> None:
    """番号を入れ始める前に取った見積は、その時の図番・分類を1回だけ控える(取り直すのは、このあと番号が変わった物だけ)"""
    from . import store
    try:
        _BASE.update(json.loads(_base_file().read_text(encoding="utf-8")))
        return
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as ex:
        print(f"シンクスの番号の控えが読めません(ファイルを確認: {_base_file()}): {ex}")
        return
    d = {}
    for p, rec in store.load_many(store.iter_json("all"), cached=True):
        its = (((rec.get("material_quote_web") or {}).get(SUP) or {}).get("items") or {}).values()
        if any(i.get("ok") and "notes" not in i for i in its):
            d[rec.get("id") or p.stem] = notes(rec)
    _base_file().parent.mkdir(parents=True, exist_ok=True)
    _base_file().write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    _BASE.update(d)


def _renum(rec: dict, w: dict, it: dict) -> bool:
    """シンクスに残っている番号が、今の図番・分類と違うか"""
    had = it.get("notes") or _BASE.get(rec.get("id") or "")
    now = notes(rec)
    return bool(had) and list(had) != now and any(now) and (w.get("note_fail") or {}).get("notes") != now


def _num(x) -> str:
    return f"{float(x):.2f}".rstrip("0").rstrip(".")


def cond(rec: dict, st: Optional[dict] = None) -> dict:
    """図面 → シンクスに頼む条件 {"ok": True, "mat", "mat_name", "procs", "size": [T,W,L] か [径,L], "qty", "key"}。頼めない時は {"ok": False, "why"}"""
    from .material_auto import _dims
    from .material_quote import _drawing_qty, _match
    c, st, alts = sx.config(), st or settings(), []
    pk = (rec.get("material_pick") or {}).get(SUP)
    if pk and pk.get("proc"):                                # 人が図面詳細で決めた条件
        return {"ok": True, "mat": pk["mat"], "mat_name": pk["mat"], "procs": [], "alts": [], "size": [float(x) for x in pk["size"]], "qty": int(pk["qty"]), "pick": pk, "key": pick_key(pk)}
    no = lambda why: {"ok": False, "why": why}   # noqa: E731
    if rec.get("process_main") in (c.get("skip_process") or []) or (rec.get("purchased") or {}).get("model"):
        return no("板金・組立・購入品は対象外")
    m = rec.get("material") or {}
    grade = str(m.get("grade") or m.get("grade_raw") or "")
    d = _dims(rec)
    if d.get("round"):
        hit = _match(grade, c.get("rods"))
        if not hit:
            return no(f"材質 {grade or '(なし)'} の丸棒はシンクスに無い")
        if not d.get("dia") or not d.get("len"):
            return no("径・長さが読めていません")
        size, procs, p = [d["dia"], d["len"]], (c.get("process") or {}).get("rod"), c.get("process") or {}
        pl, a = _match(grade, c.get("plates")), c.get("disc") or {}
        if pl and p.get("disc"):
            alts = [{"proc": str(x[0]), "name": str(x[1]), "mat": str(pl["code"]), "size": [float(d["len"]) + float(a.get("t_add") or 0), float(d["dia"]) + float(a.get("d_add") or 0)]} for x in p["disc"]]
    else:
        hit = _match(grade, c.get("plates"))
        if not hit:
            return no(f"材質 {grade or '(なし)'} はシンクスに無い")
        size = sorted(d.get("sizes") or [])
        if len(size) != 3 or not size[0]:
            return no("寸法(3辺)が読めていません")
        if size[0] < float(c.get("min_t") or 0):
            return no(f"板厚 {_num(size[0])} は薄いので頼みません")
        procs = (c.get("process") or {}).get("plate")
    size = [float(x) for x in size]
    qty = (_drawing_qty(rec) if st.get("qty_mode") == "drawing" else None) or int(st["qty"])      # 図面の数量か、設定の数量(連携アカウントで選ぶ)
    return {"ok": True, "mat": str(hit["code"]), "mat_name": hit.get("name") or "", "procs": [[str(a), str(b)] for a, b in procs or []], "alts": alts, "size": size, "qty": qty,
            "key": "|".join([str(hit["code"]), "x".join(_num(x) for x in size), str(qty)] + (["円形"] if alts else []))}


def pick_key(p: dict) -> str:
    return "|".join(["人", p["proc"], p.get("faces") or "", p["mat"], "x".join(_num(x) for x in p["size"]), str(p["qty"]), p.get("mz") or "", p.get("mc") or "", p.get("delivery") or ""])


def clean_pick(b: dict) -> dict:
    """図面詳細で人が決めた条件を確かめて、保存する形に"""
    proc = str(b.get("proc") or "")
    if proc not in dict(sx.PROCS):
        raise ValueError("加工方法を選んでください")
    if not str(b.get("mat") or "").strip():
        raise ValueError("材質を選んでください")
    n = 2 if proc in "MD" else 3
    try:
        size = [round(float(x), 2) for x in b.get("size") or []]
    except (TypeError, ValueError):
        size = []
    if len(size) != n or min(size) <= 0:
        raise ValueError("寸法を入れてください")
    if n == 3 and size[1] > size[2]:
        size[1], size[2] = size[2], size[1]                    # シンクスは 幅 ≦ 長さ
    from .supplier_basic import qty
    faces = str(b.get("faces") or "") if proc in sx.PICK_FACES else ""
    return {"proc": proc, "faces": faces, "mat": str(b["mat"]).strip(), "size": size, "qty": qty(b.get("qty")), "mz": str(b.get("mz") or "").strip()[:12], "mc": str(b.get("mc") or "").strip()[:12],
            "delivery": str(b.get("delivery") or "").strip()[:40]}


def fetch(rec_id: str, b: dict, est_fn, lock) -> tuple:
    """図面詳細の「取得」: 人が決めた条件で取り、図面に残す。取れた条件は人の条件として覚える(自動見積もこれを使う)"""
    from . import store
    p = clean_pick(b)
    path = store.find(rec_id)
    res = sx.quote(p["proc"], dict(sx.PROCS)[p["proc"]], p["mat"], p["size"], p["qty"], p["delivery"] or settings()["delivery"], p["faces"], p["mz"], p["mc"], notes=notes(store.load(path)))
    with lock:
        rec = store.load(path)
        if res.get("ok"):
            put(rec, {"key": pick_key(p)}, res)
            rec.setdefault("material_pick", {})[SUP] = {**p, "at": datetime.now().isoformat(timespec="seconds")}
            rec = est_fn().apply(rec)
        else:
            _fail(rec, p, res, "手動")
        store.save(path, rec)
    return res, rec, path


def clear_pick(rec_id: str, est_fn, lock) -> tuple:
    """人の条件をやめて、図面から決めた条件に戻す"""
    from . import store
    path = store.find(rec_id)
    with lock:
        rec = store.load(path)
        (rec.get("material_pick") or {}).pop(SUP, None)
        w = (rec.get("material_quote_web") or {}).get(SUP) or {}
        k = cond(rec).get("key")
        if (w.get("items") or {}).get(k):
            w["confirmed"] = k
        else:
            w.pop("confirmed", None)
        rec = est_fn().apply(rec)
        store.save(path, rec)
    return rec, path


def _fail(rec: dict, c: dict, res: dict, by: str) -> None:
    w = rec.setdefault("material_quote_web", {}).setdefault(SUP, {})
    nm = dict(sx.PROCS).get(c.get("proc") or "", "")
    txt = " ".join(x for x in (nm, f"材質{c.get('mat')}", "x".join(_num(x) for x in c.get("size") or []), f"×{c.get('qty')}") if x)
    log = [x for x in w.get("fail_log") or [] if x.get("cond") != txt]
    w["fail_log"] = [{"at": datetime.now().isoformat(timespec="seconds"), "cond": txt, "brief": str(res.get("error") or "取れず")[:80], "by": by}] + log[:9]


def _cond_of(it: dict, c: dict) -> dict:
    """取れた物 → 画面に出す条件。2026-12-22 の最初の版で取った物は条件が無いので、説明の文字から戻す"""
    if it.get("cond"):
        return it["cond"]
    import unicodedata
    n = lambda s: re.sub(r"\s", "", unicodedata.normalize("NFKC", s))   # noqa: E731
    sp = str(it.get("spec") or "")
    proc = next((k for k, v in sorted(sx.PROCS, key=lambda x: -len(x[1])) if n(sp).startswith(n(v))), "")
    try:
        size = [float(x) for x in sp.rsplit(" ", 1)[1].split("x")]
    except (IndexError, ValueError):
        size = c.get("size") or []
    return {"proc": proc, "faces": sx.FACES.get(proc, ""), "mat": c.get("mat") or "", "size": size, "qty": it.get("qty"), "delivery": "", "mz": "", "mc": ""}


def detail(rec: dict) -> dict:
    """図面詳細の「材料候補 → シンクス」に出す物"""
    from .estimate import material_quote_options
    st = settings()
    c = cond({**rec, "material_pick": {}}, st)
    w = (rec.get("material_quote_web") or {}).get(SUP) or {}
    items = w.get("items") or {}
    pick = (rec.get("material_pick") or {}).get(SUP)
    cur = items.get(w.get("confirmed") or "")
    now = pick or (_cond_of(cur, c) if cur else None) or ({"proc": c["procs"][0][0], "faces": sx.FACES.get(c["procs"][0][0], ""), "mat": c["mat"], "size": c["size"], "qty": c["qty"]} if c.get("ok") else {})
    hist = [{"key": k, "cond": _cond_of(v, c), "unit_price": v.get("unit_price"), "total": v.get("total"), "delivery": v.get("delivery"), "center": v.get("center"), "at": v.get("at"),
             "name": v.get("name"), "by": "人" if k.startswith("人|") else "自動"} for k, v in items.items() if v.get("ok")]
    hist.sort(key=lambda x: x.get("at") or "", reverse=True)
    return {"name": "シンクス", "shinx": True, "now": now, "by": "人" if pick else "自動", "confirmed": w.get("confirmed") or "", "history": hist, "ment": (cur or {}).get("ment") or {"z": [], "c": []},
            "why": "" if c.get("ok") else c.get("why"), "auto_fail": w.get("auto_fail"), "fail_log": w.get("fail_log") or [], "procs": sx.PROCS, "pick_faces": sx.PICK_FACES, "faces": sx.FACES, "notes": notes(rec),
            "delivery": st["delivery"], "candidates": [], "best": next((o for o in material_quote_options(rec) if o.get("supplier") == SUP), None)}


def _at(rec: dict) -> str:
    return str((rec.get("provenance") or {}).get("input_at") or (rec.get("extraction") or {}).get("at") or "")


def _state(rec: dict, st: dict) -> tuple:
    if (rec.get("extraction") or {}).get("status") in (None, "TODO", "SKIP") or rec.get("quote_target") is False or rec.get("page_kind") not in (None, "drawing", "assembly_drawing"):
        return "skip", {}
    from . import multi
    from .qty_requote import wants
    again = wants(rec, SUP)                          # 数量を変えて「再見積もりする」を選んだ図面は、古い図面でも取り直す(2026-12-24)
    if multi.parts(rec):                             # 材料が2つ以上: まだの材料を1回の見積にまとめる
        todo, ng, n = multi.missing(rec, SUP)
        if not n:
            return "nocond", {}
        if not todo:
            return ("fail" if ng else "done"), {}
        return ("old" if not again and _at(rec) < (datetime.now() - timedelta(days=int(st["days"]))).isoformat() else "todo"), {"multi": True}
    c = cond(rec, st)
    if not c["ok"]:
        return "nocond", c
    w = (rec.get("material_quote_web") or {}).get(SUP) or {}
    old = not again and _at(rec) < (datetime.now() - timedelta(days=int(st["days"]))).isoformat()
    it = (w.get("items") or {}).get(c["key"]) or {}
    if it.get("ok"):
        return ("todo", {**c, "renum": True}) if not old and _renum(rec, w, it) else ("done", c)
    if old:
        return "old", c
    return ("fail" if (w.get("auto_fail") or {}).get("key") == c["key"] else "todo"), c


def status() -> dict:
    if not _ST["cnt"] or time.time() - _ST["cnt_at"] > 60:
        from . import store
        st, n = settings(), {"done": 0, "todo": 0, "fail": 0, "nocond": 0, "skip": 0, "old": 0}
        ids = {"todo_ids": [], "fail_ids": []}
        for p, rec in store.load_many(store.iter_json("all"), cached=True):
            s = _state(rec, st)[0]
            n[s] += 1
            if s in ("todo", "fail"):
                ids[s + "_ids"].append(rec.get("id") or p.stem)
        n.update(ids)
        _ST.update(cnt=n, cnt_at=time.time())
    return {**_ST["cnt"], "hold": _ST["hold"], "last": _ST["last"]}


def merge(h: dict) -> dict:
    """一覧の下の「自動材料見積」: 白銅の進み具合にシンクスを合わせる(数は図面の枚数。両方に入る図面は1枚と数える。2026-12-22 ユーザー指示)"""
    from .stock import no_suppliers
    s = status() if settings()["enabled"] and not no_suppliers() and sx.credential_status().get("found") else None
    if not s:
        return h
    ids = {k: list(dict.fromkeys(list(h.get(k) or []) + s[k])) for k in ("todo_ids", "fail_ids")}
    return {**h, **ids, "todo": len(ids["todo_ids"]), "fail": len(ids["fail_ids"]), "shinx": {k: s[k] for k in ("todo", "fail", "hold", "last")}, "hakudo": {"todo": h.get("todo"), "fail": h.get("fail")}}


def view() -> dict:
    s = status()
    return {**settings(), "account": sx.credential_status().get("found", False), "status": {k: v for k, v in s.items() if not k.endswith("_ids")}}


def resume() -> None:
    _ST.update(hold=None, pause=0.0)
    print("シンクスの自動見積を再開しました")


def _next(st: dict) -> Optional[tuple]:
    from . import store
    from .qty_requote import wants
    best = None
    for p, rec in store.load_many(store.iter_json("all"), cached=True):
        s, c = _state(rec, st)
        if s == "todo":
            at = _at(rec)
            k = (wants(rec, SUP), not c.get("renum"), at)                     # まだ値段の無い図面が先。その中で新しい図面から
            if best is None or k > best[0]:
                best = (k, p, c)
    return best[1:] if best else None


def put(rec: dict, c: dict, res: dict) -> None:
    """結果を図面に入れる"""
    w = rec.setdefault("material_quote_web", {}).setdefault(SUP, {})
    if res.get("ok"):
        items = w.setdefault("items", {})
        items[c["key"]] = {**res, "auto": True}
        w["confirmed"] = c["key"]
        w.pop("auto_fail", None)
        w.pop("note_fail", None)
        for k in sorted(items, key=lambda x: items[x].get("at") or "")[:max(0, len(items) - 20)]:
            items.pop(k, None)
    else:
        w["auto_fail"] = {"key": c["key"], "error": res.get("error"), "brief": str(res.get("error") or "取れず")[:40], "at": datetime.now().isoformat(timespec="seconds")}
        w.pop("confirmed", None)                             # 前の寸法で取れた値段は出さない


def _none() -> dict:
    return {"ok": False, "kind": "input", "error": "加工方法が決まっていません"}


def run_one(est_fn, lock) -> Optional[bool]:
    """1件だけ取る。対象が無ければ None"""
    from . import store
    st = settings()
    nx = _next(st)
    if not nx:
        return None
    p, c = nx
    if c.get("multi"):
        return run_multi(p, est_fn, lock)[0]
    res, errs, nt = _none(), [], notes(store.load(p))
    tries = [(a, b, c["mat"], c["size"]) for a, b in c["procs"]] + [(x["proc"], x["name"], x["mat"], x["size"]) for x in c["alts"]]
    pk = c.get("pick")
    if pk:
        res = sx.quote(pk["proc"], dict(sx.PROCS)[pk["proc"]], pk["mat"], pk["size"], pk["qty"], pk.get("delivery") or st["delivery"], pk.get("faces") or "", pk.get("mz") or "", pk.get("mc") or "", notes=nt)
        errs.append(str(res.get("error") or ""))
    for code, name, mat, size in tries:                      # 4F → 取れなければ 6F(丸棒 → 板から円形)
        res = sx.quote(code, name, mat, size, c["qty"], st["delivery"], notes=nt)
        if res.get("ok") or res.get("kind") != "input":
            break
        errs.append(f"{name}: {res.get('error')}")
    if not res.get("ok") and res.get("kind") == "input":
        res["error"] = " / ".join(errs)
    with lock:
        rec = store.load(p)
        dn = (rec.get("header") or {}).get("drawing_no") or p.stem
        if res.get("ok") or res.get("kind") == "input":
            _ST.update(cnt_at=0.0)
            if c.get("renum") and not res.get("ok"):         # 番号の付け直しだけの失敗: 前に取れた値段はそのまま残し、同じ番号では繰り返さない
                rec["material_quote_web"][SUP]["note_fail"] = {"notes": nt, "error": res.get("error"), "at": datetime.now().isoformat(timespec="seconds")}
            else:
                put(rec, c, res)
            if not res.get("ok"):
                _fail(rec, c, res, "自動")
            from .qty_requote import wants
            store.save(p, est_fn().apply(rec) if res.get("ok") or wants(rec, SUP) else rec)
    spec = f"{c['mat_name']} {'x'.join(_num(x) for x in c['size'])} ×{c['qty']}"
    if res.get("ok"):
        msg = f"{dn} OK … {res.get('spec')} = {res['unit_price']:,}円/個 {res.get('delivery') or ''}" + (f" [注番 {' / '.join(x or '-' for x in nt)}]" + ("(番号が変わったので取り直し)" if c.get("renum") else ""))
    elif res.get("kind") == "input":
        msg = f"{dn} 取れず … {spec}: {res.get('error')}"
    elif res.get("kind") == "net":
        _ST["pause"] = time.time() + 900
        msg = f"{dn} 保留 … シンクスにつながりません(15分休みます)"
    else:                                                    # ログイン・納品先・画面の作り: 何度やっても同じなので、すぐ止めて知らせる
        msg = f"{dn} 止めました … {res.get('error')}"
        _ST["hold"] = f"止めています: {res.get('error')}"
    print(f"シンクス自動見積 {msg}")
    _ST["last"] = f"{datetime.now():%H:%M} {msg}"
    return bool(res.get("ok"))


def run_multi(p, est_fn, lock, again: bool = False) -> tuple:
    """材料が2つ以上の図面: シンクスで頼める材料を、1回の見積(お見積No. 1つ)にまとめて取る → (取れたか, 人に見せる文)。again = 取れている物も取り直す"""
    from . import multi, store
    st, rec = settings(), store.load(p)
    dn, nt = (rec.get("header") or {}).get("drawing_no") or p.stem, notes(rec)
    cs: dict = {}
    for x in multi.parts(rec):
        c = multi.cond_shinx(rec, x)
        if c.get("ok"):
            cs.setdefault(c["key"], c)
    todo = list(cs.values()) if again or len(cs) > 1 else [c for c in cs.values() if not multi.got(rec, SUP, c)]      # 番号をそろえるため、1つでも足りなければ全部まとめて取る
    if not todo:
        return True, "シンクスで取れる材料がありません" if not cs else "もう取れています"
    tries = [[(a, b, c["mat"], c["size"]) for a, b in c["procs"]] + [(x["proc"], x["name"], x["mat"], x["size"]) for x in c["alts"]] for c in todo]
    r = sx.quote_many([{"tries": t, "qty": c["qty"]} for t, c in zip(tries, todo)], st["delivery"], notes=nt) if len(todo) > 1 else {"single": True}
    if r.get("ok"):
        out = r["results"]
    elif r.get("single"):                                    # 1つだけ、またはまとめられない → 1行ずつ
        if r.get("kind") == "page":
            print(f"シンクス: {dn} は1回にまとめられなかったので、材料ごとに取ります({r.get('error')})")
        out = []
        for t, c in zip(tries, todo):
            res = _none()
            for code, name, mat, size in t:
                res = sx.quote(code, name, mat, size, c["qty"], st["delivery"], notes=nt)
                if res.get("ok") or res.get("kind") != "input":
                    break
            out.append(res)
            if not res.get("ok") and res.get("kind") != "input":
                r = res
                break
    else:
        out = []
    done = 0
    with lock:
        rec = store.load(p)
        for c, res in zip(todo, out):
            if res.get("ok") or res.get("kind") == "input":
                multi.put(rec, SUP, c["key"], res)
                done += bool(res.get("ok"))
        if out:
            _ST.update(cnt_at=0.0)
            store.save(p, est_fn().apply(rec))
    if not out or r.get("kind") in ("net", "login", "setting"):
        if r.get("kind") == "net":
            _ST["pause"] = time.time() + 900
        else:
            _ST["hold"] = f"止めています: {r.get('error')}"
        msg = f"{dn} 保留 … {r.get('error')}"
    else:
        msg = f"{dn} 材料{len(todo)}つ: {done}つ取れました" + (f"(お見積No. {r['web_no']} にまとめました)" if r.get("web_no") else "")
        ng = [x.get("error") for x in out if not x.get("ok")]
        msg += f" 取れず: {' / '.join(map(str, ng))}" if ng else ""
    print(f"シンクス自動見積 {msg}")
    _ST["last"] = f"{datetime.now():%H:%M} {msg}"
    return done > 0, msg


def loop(est_fn, lock) -> None:
    time.sleep(75)
    try:
        baseline()
    except Exception as ex:  # noqa: BLE001
        print(f"[!] シンクスの番号の控えを作れませんでした(アプリの修正が必要): {type(ex).__name__}: {ex}")
    while True:
        try:
            from .stock import no_suppliers
            if no_suppliers() or not settings()["enabled"] or not settings()["delivery"] or _ST["hold"] or _ST["pause"] > time.time() or not sx.credential_status().get("found"):
                time.sleep(30)
                continue
            _WAKE.wait(300 if run_one(est_fn, lock) is None else 15)
            _WAKE.clear()
        except Exception as ex:  # noqa: BLE001
            _ST["last"] = f"自動見積の失敗: {type(ex).__name__}: {ex}"
            print(f"[!] シンクス自動見積で失敗(アプリの修正が必要): {type(ex).__name__}: {ex}")
            time.sleep(300)
