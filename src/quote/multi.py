"""1枚の図面に材料が2つ以上ある物(フランジ + パイプ の溶接品など)。2026-12-24 ユーザー指示

rec["materials"] = [{"name": "フランジ", "shape": "round", "grade": "SUS304", "grade_raw": "SUS304D", "dia": 80, "len": 9, "qty": 1}, ...]
  shape: plate(板・角。sizes=[厚さ,幅,長さ]) / round(丸。dia, len) / pipe(パイプ。od, wall, len。spec に「15A Sch40」など)
  no = 図面の部品番号(風船の①②・部品欄の番号)。そろっていれば この順に並べる
  qty = 製品1個あたりの数。寸法は仕上がり。解析AIが書く(run.py put)。人が画面で直した物(materials_by = 人)は AI の値で変えない
- 2つ以上ある時だけ、この仕組みを使う。材料費・白銅・シンクスの値段は 全部の材料の合計(1個の製品あたり)
- 材料ごとの見積は、今までと同じ rec["material_quote_web"][材料屋]["items"] に条件ごとに入れる(番号・履歴もそのまま使える)
- シンクスは「行追加」で1回の見積にまとめる → お見積No. が1つになる。白銅は1行ごとに番号が付く
"""
from __future__ import annotations

import math
from typing import Optional

SHAPES = {"plate": "板・角", "round": "丸", "pipe": "パイプ"}
MAX = 12


def _f(v) -> Optional[float]:
    try:
        x = float(str(v).replace(",", "").strip())
        return x if 0 < x < 100000 else None
    except (TypeError, ValueError):
        return None


def _no(v) -> Optional[int]:
    """図面の部品番号(1・"①"・"No.1" など)→ 数。読めなければ None"""
    import re
    import unicodedata
    m = re.search(r"\d+", unicodedata.normalize("NFKC", str(v if v is not None else "")))
    return int(m[0]) if m and 0 < int(m[0]) < 1000 else None


def parts(rec: dict) -> list:
    """材料が2つ以上の図面だけ、その一覧。1つの図面は []"""
    m = rec.get("materials")
    m = [x for x in m if isinstance(x, dict)] if isinstance(m, list) else []
    return m if len(m) >= 2 else []


def clean(items, strict: bool = False) -> tuple:
    """書かれた一覧 → (そろえた一覧, 直してほしい所)。strict でなくても、寸法の欠けは残して知らせる"""
    from .normalize import Catalog
    if items in (None, "", []):
        return [], []
    if not isinstance(items, list):
        return [], ["materials は [ {...}, {...} ] の一覧で"]
    cat, out, bad = Catalog(), [], []
    for i, x in enumerate(items[:MAX], 1):
        if not isinstance(x, dict):
            bad.append(f"materials の {i}つ目が {{...}} の形になっていない")
            continue
        s = str(x.get("shape") or "").strip().lower()
        s = {"板": "plate", "角": "plate", "flat": "plate", "sheet": "plate", "丸": "round", "丸棒": "round", "rod": "round", "disc": "round", "パイプ": "pipe", "管": "pipe", "tube": "pipe"}.get(s, s)
        p: dict = {"name": str(x.get("name") or f"材料{i}").strip()[:30], "shape": s}
        no = _no(x.get("no"))
        if no:
            p["no"] = no
        raw = str(x.get("grade_raw") or x.get("grade") or "").strip()[:40]
        g = str(x.get("grade") or "").strip()
        if not g or cat.base_price(g) is None:
            m = cat.grade(g or raw)
            g = m.code if m and m.code else ""
        p.update(grade=g, grade_raw=raw)
        need = []
        if s == "plate":
            z = [_f(v) for v in (x.get("sizes") or x.get("finished_sizes") or [])]
            p["sizes"] = sorted(v for v in z if v)
            need = [] if len(p["sizes"]) == 3 else ["sizes [厚さ, 幅, 長さ]"]
        elif s == "round":
            p["dia"], p["len"] = _f(x.get("dia") or x.get("diameter_mm")), _f(x.get("len") or x.get("length_mm"))
            need = [k for k in ("dia", "len") if not p[k]]
        elif s == "pipe":
            p["od"], p["wall"], p["len"] = _f(x.get("od") or x.get("dia")), _f(x.get("wall")), _f(x.get("len") or x.get("length_mm"))
            if p["od"] and not p["wall"] and _f(x.get("id")):
                p["wall"] = round((p["od"] - _f(x["id"])) / 2, 2)
            need = [k for k in ("od", "wall", "len") if not p[k]]
        else:
            need = ["shape(plate / round / pipe)"]
        if x.get("process_main") and isinstance(x.get("features"), dict):      # この部品だけの加工(2026-12-25。partial.py が部品ごとに計算する)
            p.update(process_main=str(x["process_main"]).strip(), features=x["features"])
        if x.get("spec"):
            p["spec"] = str(x["spec"]).strip()[:40]
        try:
            p["qty"] = max(1, min(999, int(float(x.get("qty") or 1))))
        except (TypeError, ValueError):
            p["qty"] = 1
        if need:
            bad.append(f"materials の {i}つ目「{p['name']}」に {'・'.join(need)} がない")
        if not g:
            bad.append(f"materials の {i}つ目「{p['name']}」の材質『{raw}』が正規の材質名にない(codes の材質名で)")
        out.append(p)
    nos = [p.get("no") for p in out]
    if out and all(nos) and len(set(nos)) == len(nos):        # 図面の番号(①②)の順に並べる → 材料1 = ①(2026-12-24 ユーザー指示)
        out.sort(key=lambda p: p["no"])
    return out, bad


def sub(rec: dict, p: dict) -> dict:
    """材料1つを、1枚の図面のように見せる(白銅・シンクスの条件決めと材料費の計算を、そのまま使うため)"""
    g, sh = str(p.get("grade") or ""), p.get("shape")
    kind = "sus" if g.startswith("SUS") else "alu" if g[:1] == "A" and g[1:2].isdigit() or g == "アルハイス" else "steel"
    code = {"plate": {"sus": "COLD_CUT", "alu": "PLATE", "steel": "HOT_6F"}[kind], "round": "ROUND_MIGAKI", "pipe": "PIPE"}.get(sh)
    d = {"finished_sizes": list(p.get("sizes") or [])} if sh == "plate" else {"diameter_mm": p.get("dia") or p.get("od"), "length_mm": p.get("len")}
    h = rec.get("header") or {}
    from .qty_requote import effective
    q = effective(rec) or h.get("quantity")
    try:
        q = int(float(q)) * int(p.get("qty") or 1)
    except (TypeError, ValueError):
        q = None
    return {"id": rec.get("id"), "page_kind": "drawing", "quote_target": True, "category": rec.get("category"), "provenance": rec.get("provenance"), "extraction": rec.get("extraction"),
            "header": {"drawing_no": h.get("drawing_no"), "customer": h.get("customer"), "quantity": q}, "material": {"grade": g, "grade_raw": p.get("grade_raw"), "supply_code": code, "shape": "round" if sh != "plate" else "flat"},
            "dimensions": d, "features": {}, "process_main": "lathe" if sh != "plate" else "mill", "adjust": {}}


# ---------------------------------------------------------------- 材料屋の条件と、取れた見積
def cond_shinx(rec: dict, p: dict) -> dict:
    from . import shinx_auto as sa, shinx_web as sx
    if p.get("shape") == "pipe":
        return {"ok": False, "why": "パイプはシンクスに無い"}
    s = sub(rec, p)
    c = sa.cond(s)
    if not c.get("ok") and p.get("shape") == "round" and p.get("dia") and p.get("len") and p["len"] <= p["dia"]:
        # ステンレスなどの短い丸(フランジ): 丸棒も円形切断も無いので、外接する四角の板で取る
        from .material_quote import _match
        cfg = sx.config()
        hit = _match(str(p.get("grade") or ""), cfg.get("plates"))
        if hit and p["len"] >= float(cfg.get("min_t") or 0):
            st = sa.settings()
            from .material_quote import _drawing_qty
            qty = (_drawing_qty(s) if st.get("qty_mode") == "drawing" else None) or int(st["qty"])
            a = cfg.get("disc") or {}                      # 丸に削る分の取り代(円形切断・白銅と同じ。寸法ちょうどの四角では削れない。2026-12-24)
            t, d = float(p["len"]) + float(a.get("t_add") or 0), float(p["dia"]) + float(a.get("d_add") or 0)
            size = [t, d, d]
            return {"ok": True, "mat": str(hit["code"]), "mat_name": hit.get("name") or "", "procs": [[str(a), str(b)] for a, b in (cfg.get("process") or {}).get("plate") or []], "alts": [],
                    "size": size, "qty": qty, "key": "|".join([str(hit["code"]), "x".join(sa._num(x) for x in size), str(qty)])}
    return c


def cond_hakudo(rec: dict, p: dict) -> dict:
    """{"ok", "key", "ch"} か {"ok": False, "why"}"""
    import re
    from .hakudo_web import key
    from .material_quote import choice
    if p.get("shape") == "pipe":
        return {"ok": False, "why": "パイプは自動では取らない"}
    ch = choice(sub(rec, p), "hakudo")
    if ch.get("status") != "ok" or not ch.get("code") or not ch.get("size") or not ch.get("qty") or not re.fullmatch(r"[A-Z0-9]{2}", str(ch.get("process_code") or "")):
        return {"ok": False, "why": ch.get("reason") or "白銅に合う材料が見つからない"}
    return {"ok": True, "key": key(ch.get("code"), ch.get("process_code"), ch.get("size"), ch.get("qty")), "ch": ch}


COND = {"hakudo": cond_hakudo, "shinx": cond_shinx}


def got(rec: dict, sup: str, c: dict) -> Optional[dict]:
    """その条件で取れている見積"""
    if not c.get("ok"):
        return None
    w = (rec.get("material_quote_web") or {}).get(sup) or {}
    it = (w.get("items") or {}).get((w.get("part_keys") or {}).get(c["key"]) or c["key"])
    return it if it and it.get("ok") else None


def failed(rec: dict, sup: str, c: dict) -> Optional[str]:
    if not c.get("ok"):
        return None
    f = (((rec.get("material_quote_web") or {}).get(sup) or {}).get("part_fail") or {}).get(c["key"])
    return str(f.get("error") or "取れず") if f else None


def missing(rec: dict, sup: str) -> tuple:
    """(まだ頼んでいない条件の一覧, 取れなかった数, 頼める材料の数)。同じ条件の材料は1つに"""
    cs, todo, ng = [COND[sup](rec, p) for p in parts(rec)], {}, 0
    for c in cs:
        if not c.get("ok") or got(rec, sup, c):
            continue
        if failed(rec, sup, c):
            ng += 1
        else:
            todo[c["key"]] = c
    return list(todo.values()), ng, sum(1 for c in cs if c.get("ok"))


def put(rec: dict, sup: str, key: str, res: dict, got_key: Optional[str] = None) -> None:
    from datetime import datetime
    w = rec.setdefault("material_quote_web", {}).setdefault(sup, {})
    if res.get("ok"):
        w.setdefault("items", {})[got_key or key] = {**res, "auto": True}
        if got_key and got_key != key:
            w.setdefault("part_keys", {})[key] = got_key
        (w.get("part_fail") or {}).pop(key, None)
    else:
        w.setdefault("part_fail", {})[key] = {"error": str(res.get("error") or "取れず")[:160], "at": datetime.now().isoformat(timespec="seconds")}


# ---------------------------------------------------------------- 合計
def _piece(it: dict) -> Optional[float]:
    from .hakudo_web import per_piece
    return per_piece(it)


def prices(rec: dict) -> list:
    """材料ごとの値段 [{part, yen: {hakudo, shinx}(その材料1つ), why, no, delivery}]"""
    from . import qty_requote as qr
    out = []
    old = {**rec, qr.FIELD: {**(rec.get(qr.FIELD) or {}), "update": False}}              # 前の数量の図面として見る
    for p in parts(rec):
        r = {"part": p, "sup": {}}
        for sup in COND:
            c = COND[sup](rec, p)
            it, wait = got(rec, sup, c), False
            if not it and qr.wants(rec, sup) and c.get("ok") and not failed(rec, sup, c):      # 数量を変えて取り直している間は、前の数量の値段(2026-12-24)
                it = got(old, sup, COND[sup](old, p))
                wait = bool(it)
            y = _piece(it) if it else None
            r["sup"][sup] = ({"yen": round(y), "web_no": it.get("web_no"), "delivery": it.get("delivery"), "at": it.get("at"), "spec": it.get("spec") or f"{it.get('product_name') or ''} {it.get('size') or ''}".strip(), **({"stale": True} if wait else {})}
                             if y is not None else {"why": failed(rec, sup, c) or (c.get("why") if not c.get("ok") else "まだ取っていません"), "wait": bool(c.get("ok")) and not failed(rec, sup, c)})
        out.append(r)
    return out


def options(rec: dict) -> list:
    """材料屋ごとの合計(製品1個あたり)。全部の材料がそろった材料屋は complete"""
    from .estimate import _sup_label
    pr, out = prices(rec), []
    for sup in COND:
        hit = [(r["part"], r["sup"][sup]) for r in pr if r["sup"][sup].get("yen") is not None]
        if not hit:
            continue
        nos = list(dict.fromkeys(x["web_no"] for _, x in hit if x.get("web_no")))
        out.append({"supplier": sup, "supplier_label": _sup_label(sup), "label": _sup_label(sup), "yen": round(sum(x["yen"] * int(p.get("qty") or 1) for p, x in hit)), "got": len(hit), "of": len(pr),
                    "complete": len(hit) == len(pr), "web_no": " / ".join(nos), "delivery": " / ".join(dict.fromkeys(str(x["delivery"]) for _, x in hit if x.get("delivery"))),
                    "delivery_note": "", "at": max(str(x.get("at") or "") for _, x in hit), "source": "Web", "multi": True, **({"stale": True} if any(x.get("stale") for _, x in hit) else {})})
    return out


def _calc(est, rec: dict, p: dict, reasons: list) -> dict:
    """見積が無い材料の計算値(1つ)"""
    s = sub(rec, p)
    rs: list = []
    if p.get("shape") != "pipe":
        c = est.material_cost(s, rs)
    else:                                            # パイプ: 実際の重さ × 単価 × パイプの割増
        od, w, ln = p.get("od"), p.get("wall"), p.get("len")
        dens, base, k1 = est.cat.density(p.get("grade") or ""), est.cat.base_price(p.get("grade") or ""), est.cat.k1("PIPE")
        c = {}
        if od and w and ln and dens and base and k1 and w * 2 < od:
            kg = math.pi / 4 * (od * od - (od - 2 * w) ** 2) * (ln + 5) / 1000 * dens / 1000            # 切り代 5mm
            fee = float((est.cat.pricing.get("fixed_fees") or {}).get("cut_per_piece") or 0)
            c = {"stock_kg": round(kg, 4), "yen_per_piece": round(max(kg * base * k1 + fee, float(est.rules.get("material_min_price_yen", 0))))}
        else:
            rs.append("外径・肉厚・長さ・材質のどれかが足りない")
    reasons += [f"材料「{p.get('name')}」: {x}" for x in rs]
    return c


def _order(rec: dict, pr: list, r: dict) -> list:
    """この材料に使う材料屋の順。人が選んだ材料屋 → 自動: 全部の材料がそろった材料屋のうち合計の安い方。どちらもそろっていなければ、材料ごとに安い方(同じ値段なら白銅)"""
    adj = rec.get("adjust") or {}
    if adj.get("material_source") == "calc":
        return []
    want = adj.get("material_supplier")
    if want in COND:
        return [want] + [s for s in COND if s != want]
    yen = lambda x, s: x["sup"][s].get("yen")   # noqa: E731
    full = {s: sum(yen(x, s) * int(x["part"].get("qty") or 1) for x in pr) for s in COND if all(yen(x, s) is not None for x in pr)}
    if full:
        return [min(full, key=lambda s: (full[s], s != "hakudo"))]
    return sorted((s for s in COND if yen(r, s) is not None), key=lambda s: (yen(r, s), s != "hakudo"))


def auto(rec: dict) -> list:
    """自動の時に使う材料屋(2つ以上のこともある)"""
    pr = prices(rec)
    free = {**rec, "adjust": {}}
    return sorted({next((s for s in _order(free, pr, r) if r["sup"][s].get("yen") is not None), None) for r in pr} - {None})


def cost(est, rec: dict, reasons: list, qty: int = 1) -> Optional[dict]:
    """材料費(製品1個あたり)。材料ごとに 材料屋の見積(_order の順)→ 無ければ計算"""
    from . import stock
    pr = prices(rec)
    if not pr:
        return None
    k = float(est.corrections(rec).get("material") or 1.0)
    rows, total, kg, ok, used = [], 0.0, 0.0, True, set()
    for i, r in enumerate(pr, 1):
        p, n = r["part"], int(r["part"].get("qty") or 1)
        c = _calc(est, rec, p, reasons)
        adj = rec.get("adjust") or {}
        st = stock.material(est, {**sub(rec, p), "process_main": None}, n * int(qty or 1)) if p.get("shape") == "round" and not adj.get("material_source") and not adj.get("material_supplier") else None
        off = (getattr(est, "stock", None) or {}).get("no_suppliers") and adj.get("material_source") != "quote"
        sup = None if st or off else next((s for s in _order(rec, pr, r) if r["sup"][s].get("yen") is not None), None)
        used |= {sup} - {None}
        y = st["yen"] if st else r["sup"][sup]["yen"] if sup else (c["yen_per_piece"] * k if c.get("yen_per_piece") is not None else None)
        if y is None:
            ok = False
        total += (y or 0) * n
        kg += (c.get("stock_kg") or 0) * n
        from .estimate import _sup_label
        rows.append({"no": i, "name": p.get("name"), "grade": p.get("grade"), "size": size_text(p), "qty": n, "yen": None if y is None else round(y), "source": st["label"] if st else _sup_label(sup) if sup else "計算", "by": sup,
                     **({"stock": st} if st else {}), "calc": c.get("yen_per_piece"), "sup": r["sup"]})
    srcs = list(dict.fromkeys(x["source"] for x in rows))
    return {"used": sorted(used), "grade": (rec.get("material") or {}).get("grade"), "supply_code": None, "parts": rows, "yen_per_piece": round(total) if ok else None, "stock_kg": round(kg, 4),
            "source": srcs[0] if len(srcs) == 1 and srcs[0] != "計算" else "解析", "source_label": f"材料{len(rows)}つの合計(" + "・".join(f"{x['name']} {x['source']}" for x in rows) + ")"}


def round_volume_cm3(rec: dict) -> float:
    """丸い素材(丸・パイプ)の体積の合計(旋盤の時間を出すため)"""
    v = 0.0
    for p in parts(rec):
        n, ln = int(p.get("qty") or 1), p.get("len") or 0
        if p.get("shape") == "round":
            v += math.pi / 4 * (p.get("dia") or 0) ** 2 * ln / 1000 * n
        elif p.get("shape") == "pipe":
            od, w = p.get("od") or 0, p.get("wall") or 0
            v += math.pi / 4 * (od ** 2 - max(od - 2 * w, 0) ** 2) * ln / 1000 * n
    return v


def is_machined_weld(rec: dict) -> bool:
    """板金溶接ではなく切削溶接か: 丸・パイプの素材、または板金より厚い(6mm超)板が入っている"""
    return any(p.get("shape") in ("round", "pipe") or (p.get("shape") == "plate" and p.get("sizes") and p["sizes"][0] > 6) for p in parts(rec))


def size_text(p: dict) -> str:
    g = lambda v: "?" if v in (None, "") else f"{float(v):g}"   # noqa: E731
    if p.get("shape") == "plate":
        return "×".join(g(v) for v in p.get("sizes") or []) or "?"
    if p.get("shape") == "pipe":
        return f"φ{g(p.get('od'))}×t{g(p.get('wall'))}×{g(p.get('len'))}"
    return f"φ{g(p.get('dia'))}×{g(p.get('len'))}"


def first_guess(rec: dict) -> list:
    """「材料を分ける」を押した時の始めの値: 今の1つの材料"""
    d, m = rec.get("dimensions") or {}, rec.get("material") or {}
    r = bool(d.get("diameter_mm") and d.get("length_mm"))
    p = {"name": "材料1", "shape": "round" if r else "plate", "grade": m.get("grade") or "", "grade_raw": m.get("grade_raw") or "", "qty": 1}
    p.update({"dia": d.get("diameter_mm"), "len": d.get("length_mm")} if r else {"sizes": list(d.get("finished_sizes") or [])})
    return [p]


def view(rec: dict) -> dict:
    """図面詳細の「材料候補」用"""
    ps = parts(rec)
    if not ps:
        return {"multi": False, "parts": first_guess(rec)}
    m = (rec.get("estimate") or {}).get("material") or {}
    return {"multi": True, "by": rec.get("materials_by") or "解析AI", "parts": ps, "rows": [{**r, "size": size_text(r["part"])} for r in prices(rec)], "cost": m.get("parts") or [],
            "yen": m.get("yen_per_piece"), "options": options(rec), "supplier": (rec.get("adjust") or {}).get("material_supplier")}


def save(rec: dict, items) -> list:
    """人が画面で直した一覧を入れる。1つ以下なら、普通の(材料1つの)図面に戻す"""
    old = parts(rec)
    ps, bad = clean(items)
    for p in ps:                                      # 画面は加工の内訳を送って来ないので、同じ部品なら残す
        o = next((x for x in old if x.get("name") == p.get("name") and x.get("shape") == p.get("shape")), None)
        if o and o.get("features") and "features" not in p:
            p.update(process_main=o.get("process_main"), features=o["features"])
    if bad and len(ps) >= 2:
        raise ValueError(" / ".join(bad))
    if len(ps) >= 2:
        rec["materials"], rec["materials_by"] = ps, "人"
    else:
        rec["materials"], rec["materials_by"] = [], "人"          # 空 = 人が「分けない」と決めた(AI の値で戻さない)
    from . import partial
    partial.after_materials(rec, old)
    return ps
