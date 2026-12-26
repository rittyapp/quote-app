"""原価を分類に分けて持つ・部分見積もり・社内/外注・売価からの割り振り(2026-12-25 ユーザー指示)

adjust に入れる物(人が決めた事だけ。計算は毎回ここで作る):
  partial   = {"on": True, "exclude": [キー…], "per": 製品1台に使う数, "name": 呼び名, "qty": 個数(人が入れた時だけ),
               "machining_yen" / "material_yen" / "outsourcing_yen" / "subcontract_yen": 部分だけの人の値, "proc_yen": {キー: 円},
               "margin_rate" / "margin_rate_out": 部分だけの粗利率}
  proc_yen  = {キー: 円/個}     分類ごとの人の値(部分にしていない時)
  proc_out  = [キー…]           外注に出す分類(社内の加工費ではなく外注費に入れる)
  proc_add  = [キー…]           計算には無いが、人が足した分類(値は人が入れる)
  from_price = 円/個            「売価から」: 売価を決め、人の値と材料屋の見積を動かさずに、残りを社内の加工へ割り振る
  rule_overrides.margin_rate_out = 外注だけの粗利率
キー: 加工 = 分類(lathe・mill・sheet・weld …。部品ごとの計算がある時は lathe@2 = 2つ目の材料)、材料 = m1・m2…(1つの材料は mat)、処理 = heat・surface・extra
部分の「1個」= 部品1個。数量 = 台数 × per。人が全体に入れた値は消さない(全体に戻せば元のまま)"""
from __future__ import annotations

import copy
from datetime import datetime
from typing import Optional

GRP = {"lathe": "旋盤", "mill": "フライス", "sheet": "板金", "weld": "溶接", "grind": "研削", "edm": "放電・ワイヤー", "resin": "樹脂切削", "cut": "切断",
       "assembly": "組立", "lining": "ライニング", "other": "その他の加工", "common": "共通(図面確認・検査)"}
_RATE = {"LATHE": "lathe", "MACHINING": "mill", "MILL": "mill", "MACHINING5": "mill", "SHEET": "sheet", "BEND": "sheet", "WELD": "weld", "GRIND": "grind", "WEDM": "edm",
         "EDM": "edm", "RESIN": "resin", "CUT": "cut", "ASSEMBLY": "assembly", "LINING": "lining", "INSPECTION": "common", "DEBURR": "common"}
OUTS = {"heat": "熱処理", "surface": "表面処理", "extra": "ほかの外注処理"}
COMMON = ("図面確認・プログラム", "精密品の追加準備", "検査表作成")
OWN = ("machining_yen", "material_yen", "outsourcing_yen", "subcontract_yen")
MARGINS = ("margin_rate", "margin_rate_out")
PART_PM = ("lathe", "mill", "lathe+mill", "sheet_flat", "sheet_bend", "sheet_cut", "resin", "grind")


def group(item: dict) -> str:
    return "common" if item.get("name") in COMMON else _RATE.get(str(item.get("rate") or ""), "other")


def key_of(item: dict) -> str:
    """検査・図面確認は部品ごとに分けない(どの部品の物でも「共通」)"""
    g = group(item)
    return g + (f"@{item['pno']}" if item.get("pno") and g != "common" else "")


def _a(rec: dict) -> dict:
    return rec.get("adjust") or {}


def on(rec: dict) -> dict:
    p = _a(rec).get("partial")
    return p if isinstance(p, dict) and p.get("on") else {}


def overrides(rec: dict) -> dict:
    """この図面だけのルール。部分見積もり中に変えた粗利率は部分だけの物(全体の値段は変えない)"""
    return {**(_a(rec).get("rule_overrides") or {}), **{k: v for k, v in on(rec).items() if k in MARGINS and v not in (None, "")}}


def margin_out(est, rec: dict) -> Optional[float]:
    m = overrides(rec).get("margin_rate_out")
    m = m if m not in (None, "") else (est.corr or {}).get("margin_rate_out")
    return float(m) if m not in (None, "") and 0 <= float(m) < 0.95 else None


def active(est, rec: dict) -> bool:
    a = _a(rec)
    return bool(on(rec) or a.get("proc_yen") or a.get("proc_out") or a.get("from_price") not in (None, "") or margin_out(est, rec) is not None)


def per(rec: dict) -> int:
    """1台に使う数 = 図面の中で数えた個数(材料の行の個数)。人が入れた数が先。残した材料が1種類だけの時に使う(2種類以上残した時は 1台分で数える)"""
    P = on(rec)
    if not P:
        return 1
    n = P.get("per")
    if n in (None, ""):
        ms, ex = mats(rec), set(P.get("exclude") or [])
        keep = [m for m in ms if m["key"] not in ex]
        n = keep[0].get("qty") if len(ms) > 1 and len(keep) == 1 else 1
    try:
        return max(1, int(float(n or 1)))
    except (TypeError, ValueError):
        return 1


def pieces(rec: dict, q: int) -> int:
    """見積もる個数。部分の時は 台数 × 1台に使う数(人が個数を入れていれば、それ)"""
    p = on(rec)
    return int(p["qty"]) if p.get("qty") else int(q) * per(rec) if p else int(q)


def mats(rec: dict) -> list:
    from . import multi
    ps = multi.parts(rec)
    if ps:
        return [{"key": f"m{i}", "label": p.get("name") or f"材料{i}", "size": multi.size_text(p), "grade": p.get("grade"), "qty": int(p.get("qty") or 1), "part": p} for i, p in enumerate(ps, 1)]
    return [{"key": "mat", "label": "材料", "size": "", "grade": (rec.get("material") or {}).get("grade"), "qty": 1, "part": None}]


def label(rec: dict, key: str) -> str:
    if key in OUTS:
        return OUTS[key]
    for m in mats(rec):
        if m["key"] == key:
            return m["label"]
    g, _, no = key.partition("@")
    nm = next((m["label"] for m in mats(rec) if m["key"] == f"m{no}"), "") if no else ""
    return GRP.get(g, g) + (f"({nm})" if nm else "")


def machining_parts(est, rec: dict, qty: int, reasons: list) -> Optional[dict]:
    """部品(材料)ごとに加工(process_main・features)が書いてある図面: 部品ごとに計算し、溶接などは図面全体の物を足す。書いていなければ None"""
    from . import multi
    from .estimate import _clean_features
    ps = [(i, p) for i, p in enumerate(multi.parts(rec), 1) if p.get("process_main") in PART_PM and isinstance(p.get("features"), dict)]
    if not ps or rec.get("_one"):
        return None
    rs: list = []
    base = est.machining({**rec, "_one": True}, qty, rs)
    items, covered = [], set()
    for i, p in ps:
        n, s = int(p.get("qty") or 1), multi.sub(rec, p)
        r = {**s, "process_main": p["process_main"], "features": p["features"], "precision_class": rec.get("precision_class"), "adjust": {"unit_minutes": _a(rec).get("unit_minutes")}, "_one": True}
        rr: list = []
        for it in est.machining(_clean_features(r)[0], qty * n, rr)["items"]:
            if it["name"] in COMMON:
                continue
            k = it.get("key") or f"{it['kind']}:{it['name']}"
            it = {**it, "pno": i, "part": p.get("name"), "key": f"{k}|部品{i}", "detail": " ".join(x for x in (f"[{p.get('name')}]", it.get("detail") or "") if x)}
            if it["kind"] == "part" and n > 1:
                it["minutes"] = round(it["minutes"] * n, 2)
            items.append(it)
            covered.add(group(it))
        reasons += [f"部品「{p.get('name')}」: {x}" for x in rr]
    full = len(ps) == len(multi.parts(rec))
    keep = [it for it in base["items"] if group(it) in ("weld", "common", "assembly", "lining") or not (full or group(it) in covered)]
    reasons += [x for x in rs if not full or "溶接" in x]
    return est._totals(keep + items, est.rules["charge_rates"], base["process_main"], base["material_time_factor"], base["size_factor"], qty)


def _num(v) -> Optional[float]:
    return float(v) if v not in (None, "") else None


def compute(est, rec: dict, qty: int, main: bool = True) -> dict:
    """分類ごとの値から、原価・売価を出す。qty = 見積もる個数(部分の時は部品の個数)。戻り値の形は estimate.unit_price と同じ"""
    from .estimate import round_price
    a, P = _a(rec), on(rec)
    ex, n = set(P.get("exclude") or []), per(rec)
    out_keys, prod = set(a.get("proc_out") or []), max(1, round(qty / n))
    split = bool(P or a.get("proc_yen") or out_keys)                       # 分類で組み立て直す(仕入れ見積の丸ごとの値は使わない)
    ms = mats(rec)
    mat_ex = [m for m in ms if m["key"] in ex]
    notes: list = []

    def mine(k: str, blocked: bool) -> Optional[float]:
        """人の値: 部分に入れた値 → 全体に入れた値(含まない物がその中に無く、1個の意味が同じ時だけ)"""
        own, whole = _num(P.get(k)), _num(a.get("machining_override" if k == "machining_yen" else k))
        if own is not None or not P or whole is None:
            return own if own is not None or P else whole
        if blocked or n > 1:
            notes.append(f"{ {'machining_yen': '加工', 'material_yen': '材料', 'outsourcing_yen': '処理', 'subcontract_yen': '外注'}[k] }に入れた全体の値 {whole:,.0f} 円は、部分見積もりでは使っていません(全体に戻すと効きます)")
            return None
        return whole
    drop = {"machining_override", "outsourcing_yen", "subcontract_yen", "override_unit_price", "partial"} | ({"material_yen"} if P and (mat_ex or n > 1) else set())
    base = est._unit_full({**rec, "adjust": {k: v for k, v in a.items() if k not in drop}}, prod, buy=not split and a.get("subcontract_yen") in (None, ""))
    corr, bought = base["corrections"], bool((base.get("buy_quote") or {}).get("applied"))
    kc = corr["process"] * corr["global"] * corr["drawing"] * corr.get("size", 1.0) * corr.get("price", 1.0)

    # ---- 材料
    mat = dict(base["material"])
    my, parts = mat.get("yen_per_piece"), mat.get("parts") or []
    if P and (mat_ex or n > 1):
        if parts:
            keep = [x for x in parts if f"m{x['no']}" not in ex]
            my = None if any(x.get("yen") is None for x in keep) else sum(x["yen"] * int(x.get("qty") or 1) for x in keep)
            mat["used"] = sorted({x["by"] for x in keep if x.get("by")})
        elif mat_ex:
            my = 0
        my = None if my is None else my / n
    v = mine("material_yen", bool(mat_ex)) if P else None
    if v is not None and (_num(P.get("material_yen")) is not None):
        my = v
        mat.update(override=True, source="人", source_label="ユーザー入力")
    mat_yen = round(my) if my is not None else None

    # ---- 加工(分類ごと)
    rows: dict = {}
    hum = {**({k: _num(v) / n for k, v in (a.get("proc_yen") or {}).items()} if P else a.get("proc_yen") or {}), **(P.get("proc_yen") or {})}
    items = base["machining"]["items"]
    for it in items:
        r = rows.setdefault(key_of(it), {"calc": 0.0, "minutes": 0.0})
        y = it["minutes"] * est.rules["charge_rates"][it["rate"]] / 60
        r["calc"] += (y / qty if it["kind"] == "lot" else y / n) * kc
        r["minutes"] += it["minutes"]
    for k in [*(a.get("proc_add") or []), *hum, *out_keys]:
        rows.setdefault(k, {"calc": 0.0, "minutes": 0.0, "added": True})
    inc = bought and bool(base["machining"].get("buy_included"))
    for k, r in rows.items():
        h = _num(hum.get(k))
        r.update(key=k, group=k.partition("@")[0], label=label(rec, k), calc=0.0 if inc else r["calc"], user=h is not None, out=k in out_keys, excluded=k in ex)
        r["yen"] = h if h is not None else r["calc"]
    live = [r for r in rows.values() if not r["excluded"]]
    ins, exts = [r for r in live if not r["out"]], [r for r in live if r["out"]]
    mo = mine("machining_yen", any(r["excluded"] for r in rows.values()) or bool(out_keys))
    inside = mo if mo is not None else sum(r["yen"] for r in ins)

    # ---- 外注・処理
    sv = mine("subcontract_yen", True) if P else _num(a.get("subcontract_yen"))
    if sv is None and bought:
        sv = float(base["subcontract"]["yen_per_piece"])
    outside = sum(r["yen"] for r in exts) + (sv or 0)
    lines = [l for l in base["outsourcing"]["lines"] if (l.get("group") or "extra") not in ex]
    gone = len(lines) != len(base["outsourcing"]["lines"])
    oy = mine("outsourcing_yen", gone)
    lot = sum(l["lot_yen"] + (l.get("shipping") or 0) for l in lines)
    outs = {**base["outsourcing"], "lines": lines, "lot_yen": round(lot), "yen_per_piece": round(oy) if oy is not None else round(lot / n / prod), **({"override": True} if oy is not None else {})}

    # ---- 売価
    mg = base["margin_rate"]
    fi = 1 / (1 - mg) if mg is not None else est.rules["sell_factor"]
    mout = margin_out(est, rec)
    fo, cust = (1 / (1 - mout) if mout is not None else fi), corr["customer"]
    P0 = _num(P.get("from_price") if P else a.get("from_price")) if main else None
    want = None
    if P0 is not None:
        want = (P0 / cust - (outside + outs["yen_per_piece"]) * fo) / fi - (mat_yen or 0)          # 社内の加工に使ってよい額
        free = [r for r in ins if not r["user"]] if mo is None and not inc else []
        if free:
            left, w = max(want - sum(r["yen"] for r in ins if r["user"]), 0.0), sum(r["calc"] for r in free)
            for r in free:
                r["yen"], r["alloc"] = left * (r["calc"] / w if w > 0 else 1 / len(free)), True
            inside = sum(r["yen"] for r in ins)
        elif not ins or mo is not None or inc:
            notes.append("売価から: 加工は人の値か仕入れ見積なので動かしていません(差は粗利に出ます)")
        else:
            notes.append("売価から: 加工が全部 人の値なので動かしていません(差は粗利に出ます)")
    cost_in, cost_out = (mat_yen or 0) + inside, outside + outs["yen_per_piece"]
    cost = cost_in + cost_out
    raw = cost_in * fi * cust + cost_out * fo * cust
    price = round(P0) if P0 is not None else round_price(raw, est.rules["rounding"])
    if a.get("override_unit_price") and not P and P0 is None:
        price = int(a["override_unit_price"])
    for r in rows.values():
        r["yen"], r["calc"], r["minutes"] = round(r["yen"]), round(r["calc"]), round(r["minutes"], 1)
    order = list(GRP)
    rl = sorted(rows.values(), key=lambda r: (order.index(r["group"]) if r["group"] in order else 99, r["key"]))
    calc_in = sum(r["calc"] for r in ins)
    mach = {**base["machining"], "items": [it for it in items if key_of(it) not in ex], "calc_yen_per_piece": round(calc_in / kc) if kc else round(calc_in), "correction": round(kc, 4),
            "analysis_yen_per_piece": round(calc_in), "yen_per_piece": round(inside)}
    mach.pop("override", None)
    if mo is not None:
        mach["override"] = True
    if any(r["user"] for r in ins):
        mach["by_group"] = True
    for k in ("lot", "part"):
        mach[f"{k}_minutes"] = round(sum(i["minutes"] for i in mach["items"] if i["kind"] == k), 1)
        mach[f"{k}_yen"] = round(sum(i["minutes"] * est.rules["charge_rates"][i["rate"]] / 60 for i in mach["items"] if i["kind"] == k))
    mat["yen_per_piece"] = mat_yen
    if P and parts:
        mat["parts"] = [{**x, "excluded": f"m{x['no']}" in ex} for x in parts]
    base.update(qty=qty, material=mat, machining=mach, outsourcing=outs, cost_per_piece=round(cost), cost_plain=round(cost), price_raw=round(raw), unit_price=price, amount=price * qty,
                subcontract={"yen_per_piece": round(outside), "user": sv is not None and not bought, "buy": bought, "groups": [r["label"] for r in exts]}, below_cost=price < round(cost),
                loss=max(0, round(cost) - price), material_missing=mat_yen is None, margin_rate_out=mout, override=bool(a.get("override_unit_price")) and not P and P0 is None,
                cost_split={"in": round(cost_in, 2), "out": round(cost_out, 2), "fi": fi, "fo": fo}, proc_rows=rl, out_groups=sorted({l.get("group") or "extra" for l in base["outsourcing"]["lines"]}),
                real_margin=round(1 - cost / price, 4) if price else None, from_price=P0, reasons=[*base["reasons"], *notes])
    return base


def names(rec: dict, rows: Optional[list] = None, outs=None) -> dict:
    """outs = この図面にある処理(無い処理は「含まない物」に出さない)。{"kept", "excluded", "name"} 画面・見積書に出す言葉"""
    P, ex = on(rec), set(on(rec).get("exclude") or [])
    ms = mats(rec)
    km = [m["label"] for m in ms if m["key"] not in ex and m["key"] != "mat"]
    kg = list(dict.fromkeys(GRP.get(r["group"], r["group"]) for r in rows or [] if not r["excluded"] and r["group"] != "common" and (r["yen"] or r["user"])))
    auto = "・".join(km) if km and len(km) < len(ms) else "・".join(kg) + "のみ" if kg else "一部"
    order = [m["key"] for m in ms] + [r["key"] for r in rows or []] + list(OUTS)
    return {"name": str(P.get("name") or "").strip() or auto, "kept": km + kg, "excluded": [label(rec, k) for k in sorted((k for k in ex if outs is None or k not in OUTS or k in outs), key=lambda k: order.index(k) if k in order else 999)]}


def after_materials(rec: dict, old: list) -> None:
    """材料の分け方が変わった: 前の番号で選んだ部分見積もりは使えないので、全体に戻して知らせる"""
    from . import multi
    sig = lambda ps: [(p.get("name"), p.get("shape")) for p in ps]   # noqa: E731
    if on(rec) and sig(old) != sig(multi.parts(rec)):
        rec["adjust"]["partial"] = {"on": False}
        rs = rec.setdefault("quality", {}).setdefault("review_reasons", [])
        m = "材料の分け方が変わったので、部分見積もりを全体の見積もりに戻しました(原価で選び直してください)"
        if m not in rs:
            rs.append(m)


def suffix(rec: dict) -> str:
    """見積書・テックスの品名の後ろに付ける印(全体の見積と間違えないため)"""
    d = (rec.get("estimate") or {}).get("partial") or {}
    return f"(部分: {d['name']})" if on(rec) and d.get("name") else ""


def info(est, rec: dict, main: dict, q: int) -> Optional[dict]:
    """estimate に残す部分見積もりの説明。全体の値段も一緒に残す"""
    if not on(rec):
        return None
    whole = {**rec, "adjust": {k: v for k, v in _a(rec).items() if k != "partial"}}
    w = getattr(est, "_base", est).for_record(whole).unit_price(whole, q)
    return {**names(rec, main.get("proc_rows"), main.get("out_groups") or []), "per": per(rec), "products": q, "full_cost": w["cost_per_piece"], "full_price": w["unit_price"]}


# ---------------------------------------------------------------- 画面
def view(est, rec: dict) -> dict:
    """図面詳細の「原価」用: 材料・加工・処理の行と、含む/含まない・社内/外注・人の値"""
    from .estimate import _clean_features
    r = est.with_ai_fills(_clean_features(rec)[0])[0]
    r = est.precision_stock(r)[0]
    e = est.for_record(r)
    q = int((r.get("header") or {}).get("quantity") or 1)
    nq = pieces(r, q)
    c = compute(e, r, nq)
    P, ex = on(r), set(on(r).get("exclude") or [])
    by = {x["no"]: x for x in c["material"].get("parts") or []}
    ml = []
    for i, m in enumerate(mats(r), 1):
        x = by.get(i)
        y = (x.get("yen") * m["qty"] if x and x.get("yen") is not None else None) if x else None if m["key"] in ex else c["material"].get("yen_per_piece")
        ml.append({**{k: m[k] for k in ("key", "label", "size", "grade", "qty")}, "yen": None if y is None else round(y / (per(r) if x else 1)), "source": x.get("source") if x else c["material"].get("source_label"),
                   "excluded": m["key"] in ex, "own": bool(m["part"] and m["part"].get("process_main") in PART_PM and isinstance(m["part"].get("features"), dict))})
    full = e._unit_full({**r, "adjust": {k: v for k, v in _a(r).items() if k != "partial"}}, q, buy=False)["outsourcing"]["lines"]
    ol = {}
    for l in full:
        k = l.get("group") or "extra"
        o = ol.setdefault(k, {"key": k, "label": OUTS.get(k, k), "detail": [], "yen": 0.0, "excluded": k in ex})
        o["detail"].append(l.get("label") or "")
        o["yen"] += (l["lot_yen"] + (l.get("shipping") or 0)) / q / per(r)
    have = {x["key"] for x in c["proc_rows"]}
    return {"on": bool(P), "name": P.get("name") or "", "auto_name": names(r, c["proc_rows"])["name"], "per": per(r), "qty": nq, "products": q, "mats": ml, "rows": c["proc_rows"],
            "outs": [{**o, "yen": round(o["yen"]), "detail": "・".join(x for x in o["detail"] if x)} for o in ol.values()], "add": [{"key": k, "label": v} for k, v in GRP.items() if k not in have and k != "common"],
            "from_price": c["from_price"], "loss": c["loss"], "cost": c["cost_per_piece"], "price": c["unit_price"], "real_margin": c["real_margin"], "margin": c["margin_rate"], "margin_out": c["margin_rate_out"],
            "inside": c["machining"]["yen_per_piece"], "outside": c["subcontract"]["yen_per_piece"], "total_user": bool(c["machining"].get("override"))}


# ---------------------------------------------------------------- 人の操作
def _only(rec: dict, no: int, rows: list) -> dict:
    """「この部品だけ」: ほかの材料・溶接・板金・処理を外す"""
    ms = mats(rec)
    m = next((x for x in ms if x["key"] == f"m{no}"), None)
    if not m:
        raise ValueError("その部品がありません")
    keys = {r["key"] for r in rows}
    own = {k for k in keys if k.endswith(f"@{no}")}
    round_ = (m["part"] or {}).get("shape") in ("round", "pipe")
    fit = {"lathe", "mill"} if round_ else {"sheet", "mill", "cut"}
    keep = own | {"common"} if own else fit | {"common"}
    ex = [x["key"] for x in ms if x is not m] + sorted(k for k in keys if k not in keep) + list(OUTS)
    add = [] if own or keys & fit else ["lathe" if round_ else "sheet"]
    return {"on": True, "exclude": ex, "per": m["qty"], "name": m["label"], "_add": add}


def edit(est, rec: dict, op: str, key: str = "", value=None) -> str:
    """画面からの1つの操作。戻り値 = 画面に出す一言"""
    a = rec.setdefault("adjust", {})
    old = copy.deepcopy(a)
    P = a.get("partial") if isinstance(a.get("partial"), dict) else {}
    num = None if value in (None, "") or op not in ("per", "yen", "margin", "margin_out") else float(str(value).replace(",", "").replace("¥", "").replace("円", "").strip())
    valid = {m["key"] for m in mats(rec)} | set(OUTS)
    if op in ("exclude", "include", "yen", "inout", "add"):
        g = key.partition("@")[0]
        if key not in valid and g not in GRP:
            raise ValueError("その行がありません")
    msg = ""
    if op == "exclude":
        P = {**P, "on": True, "exclude": sorted(set(P.get("exclude") or []) | {key})} if P.get("on") else {**P, "on": True, "exclude": [key]}
        msg = f"「{label(rec, key)}」を含めない部分見積もりにしました"
    elif op == "include":
        P = {**P, "exclude": [k for k in P.get("exclude") or [] if k != key]}
        if not P["exclude"]:
            P["on"] = False
        msg = f"「{label(rec, key)}」を含めました" + ("" if P["on"] else "。含まない物が無くなったので、全体の見積もりに戻りました")
    elif op == "only":
        new = _only(rec, int(key), view(est, rec)["rows"])
        a["proc_add"] = sorted(set(a.get("proc_add") or []) | set(new.pop("_add"))) or None
        P = {**{k: v for k, v in P.items() if k in OWN + MARGINS or k == "proc_yen"}, **new} if P.get("name") == new["name"] else new
        msg = f"「{new['name']}」だけの部分見積もりにしました(1個 = {new['name']} 1つ)"
    elif op == "off":
        P = {**P, "on": False}                          # 入れた値は残す(また部分にした時に使う)
        msg = "全体の見積もりに戻しました"
    elif op == "name":
        P = {**P, "name": str(value or "").strip()[:30]}
    elif op == "per":
        if num is None or num < 1 or num != int(num):
            raise ValueError("1台に使う数は 1 以上の整数で入れてください")
        P = {**P, "per": int(num)}
        P.pop("qty", None)
    elif op == "yen":                                   # 分類の値(空 = 計算に戻す)
        if num is not None and num < 0:
            raise ValueError("0 以上の数を入れてください")
        box = dict((P if P.get("on") else a).get("proc_yen") or {})
        box.pop(key, None) if num is None else box.__setitem__(key, num)
        if P.get("on"):
            P = {**P, "proc_yen": box}
            if num is not None and P.pop("machining_yen", None) is not None:
                msg = "加工単価の合計に入れていた値をやめて、分類ごとの値の合計にしました"
        else:
            a["proc_yen"] = box or None
            if num is not None and a.pop("machining_override", None) is not None:
                msg = "加工単価の合計に入れていた値をやめて、分類ごとの値の合計にしました"
    elif op == "add":
        a["proc_add"] = sorted(set(a.get("proc_add") or []) | {key})
        if P.get("on"):
            P = {**P, "exclude": [k for k in P.get("exclude") or [] if k != key]}
    elif op == "remove":                                # 人が足した分類を消す
        a["proc_add"] = [k for k in a.get("proc_add") or [] if k != key] or None
        a["proc_out"] = [k for k in a.get("proc_out") or [] if k != key] or None
        a["proc_yen"] = {k: v for k, v in (a.get("proc_yen") or {}).items() if k != key} or None
        P = {**P, "proc_yen": {k: v for k, v in (P.get("proc_yen") or {}).items() if k != key}} if P else P
    elif op == "inout":
        s = set(a.get("proc_out") or [])
        s.add(key) if value == "out" else s.discard(key)
        a["proc_out"] = sorted(s) or None
        msg = f"「{label(rec, key)}」を{'外注' if value == 'out' else '社内'}にしました"
    elif op == "mode":                                  # 原価から / 売価から
        box = P if P.get("on") else a
        if value == "price":
            box["from_price"] = est.estimate(rec).get("unit_price")
            msg = "売価を決めて、残りを社内の加工に割り振ります"
        else:
            box.pop("from_price", None)
            msg = "原価から売価を出します"
    elif op == "shop":                                  # 加工屋の参考値を外注費に使う(材料・加工込みの値段なので、材料と社内の加工は 0 にする)。処理はそのまま
        from . import corr_book
        if P.get("on"):
            raise ValueError("部分見積もり中は使えません(全体の見積もりに戻してから押してください)")
        s = next((x for x in corr_book.shop_quotes(est.corr or {}, est.estimate(rec)) if x["name"] == key), None)
        if not s:
            raise ValueError("その加工屋の計算式がありません")
        a.update(material_yen=0, machining_override=0, subcontract_yen=s["yen"])
        a.pop("proc_yen", None)
        a.pop("proc_out", None)
        msg = f"外注費を {s['yen']:,} 円にしました({key} の参考値。材料と社内の加工は 0)。やめる時は一覧の「戻す」"
    elif op in ("margin", "margin_out"):
        ro = P if P.get("on") else dict(a.get("rule_overrides") or {})
        k = "margin_rate" if op == "margin" else "margin_rate_out"
        if num is None:
            ro.pop(k, None)
        elif not 0 <= num < 95:
            raise ValueError("粗利率は 0〜95% の範囲で入れてください")
        else:
            ro[k] = round(num / 100, 4)
        if not P.get("on"):
            a["rule_overrides"] = ro or None
    else:
        raise ValueError("その操作はありません")
    if P:
        a["partial"] = {k: v for k, v in P.items() if v not in (None, "", {}, []) or k == "on"}
    for k in ("proc_add", "proc_out", "proc_yen", "rule_overrides"):
        if not a.get(k):
            a.pop(k, None)
    ch = sorted(k for k in set(old) | set(a) if old.get(k) != a.get(k))
    if ch:
        rec.setdefault("adjust_history", []).append({"at": datetime.now().isoformat(timespec="seconds"), "by": "user", "fields": ch, "old": {k: old.get(k) for k in ch}, "new": {k: a.get(k) for k in ch},
                                                     "note": f"原価の分類: {msg or op} {label(rec, key) if key and op != 'only' else ''}{'' if value in (None, '') else f' = {value}'}".strip()})
    return msg
