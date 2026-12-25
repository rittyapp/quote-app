"""一覧の直接入力(ユーザー指示 2026-10-23):
  「数量も含めてそれより右側は全て直接入力して図面詳細を変更できるように」
  「原価(見積原価)の入力があったら自動で図面補正を変える」「補正を変えたら見積原価を変える」
  「一番右に入力を戻すボタン(ユーザー入力を消しますか？)」「図面補正が1以外なら変化した部分の色を変える」
  「外注 → 処理」(外注 = 熱処理・表面処理 + 送料 なので「処理」と呼ぶ)

計算のつながり(estimate.py r10.1):
  見積原価 = 材料×材質補正 + 加工(計算)×工程補正×全体補正×図面補正 + 処理
  見積売価 = 見積原価 ÷ (1 − 粗利率) × 客先補正 (端数は切り上げ表)
一覧で入れた値は、次のように「図面ごとの調整(adjust)」に直して保存する(最後に入れた値が勝つ):
  数量        → header.quantity(元の値は list_edit_orig に1回だけ残し、「戻す」で戻す)
  見積原価    → 加工の上書き adjust.machining_override = 原価 − 材料 − 処理 − 外注(2026-10-25 上書きに統一。図面補正は変えない)
  加工        → 加工の上書き adjust.machining_override(空欄=解析ページの値に戻す=「解析反映」)
  図面補正    → そのまま(見積原価・見積売価が変わる)
  材料        → adjust.material_yen(材質補正の前の値に直す)
  処理        → adjust.outsourcing_yen(図面ごとの処理費 円/個)
  見積売価    → この図面だけの粗利率 adjust.rule_overrides.margin_rate を逆算(補正を変えると売価も動く)
  実績原価・実績売価 → actual.cost_unit / actual.sell.unit_price (実績粗利率は計算で出す。入力しない)
「戻す」は見積の調整(adjust)と数量を元に戻す。実績原価・実績売価・仕入れ先候補は消さない。
"""
from __future__ import annotations

import copy
import math
from datetime import datetime
from typing import Optional

EDITABLE = ("size", "subcontract_yen", "qty", "cost", "unit_price", "drawing_factor", "material_yen", "machining_yen", "outsourcing_yen",
            "actual_cost", "actual_sell")
LABEL = {"size": "サイズ", "subcontract_yen": "外注費", "qty": "数量", "cost": "見積原価", "unit_price": "見積売価", "drawing_factor": "図面補正", "material_yen": "材料",
         "machining_yen": "加工", "outsourcing_yen": "処理", "actual_cost": "実績原価", "actual_sell": "実績売価"}
KEEP_ON_RESET = ("remark", "note")          # 「戻す」でも残す(メモ類)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _num(v) -> Optional[float]:
    if v in (None, ""):
        return None
    f = float(str(v).replace(",", "").replace("¥", "").replace("円", "").strip())
    return int(f) if f.is_integer() else f


def flags(rec: dict) -> dict:
    """一覧の色付け用: どの欄に人の入力が効いているか"""
    a = rec.get("adjust") or {}
    from . import partial
    P = partial.on(rec)
    if P:                                    # 部分見積もり中は、部分に入れた値で色を付ける
        a = {**{k: v for k, v in a.items() if k not in partial.OWN and k != "machining_override"}, **{k: P[k] for k in partial.OWN if k in P}, "machining_override": P.get("machining_yen")}
    ro = partial.overrides(rec)
    df = a.get("drawing_factor", 1.0)
    return {"drawing_factor": df not in (None, 1, 1.0),
            "material_yen": a.get("material_yen") not in (None, ""),
            "outsourcing_yen": a.get("outsourcing_yen") not in (None, ""),
            "subcontract_yen": a.get("subcontract_yen") not in (None, ""),
            "machining_yen": a.get("machining_override") not in (None, "") or bool((P or a).get("proc_yen")),
            "margin": ro.get("margin_rate") not in (None, ""),
            "qty": "qty" in (rec.get("list_edit_orig") or {}),
            "detail": bool(a.get("minutes") or a.get("extra_items") or ro.get("charge_rates") or a.get("decided")
                           or a.get("override_unit_price")),
            "any": bool({k: v for k, v in a.items() if k not in KEEP_ON_RESET and not (k == "drawing_factor" and v in (None, 1, 1.0))})
                   or "qty" in (rec.get("list_edit_orig") or {})}


def _drop_decided(adj: dict, key: str) -> None:
    """一覧で見積原価/見積売価を入れたら、前に「決定」した値は使わない(一覧の値が最新の人の判断)"""
    d = adj.get("decided")
    if isinstance(d, dict) and d.get(key) is not None:
        d = {**d, key: None}
        if d.get("cost") is None and d.get("unit_price") is None:
            adj.pop("decided", None)
        else:
            adj["decided"] = d


def apply(est, rec: dict, field: str, value) -> str:
    """一覧の1マスの入力を図面データに反映する。戻り値: 画面に出す一言(空ならなし)。合わない値は ValueError。"""
    if field not in EDITABLE:
        raise ValueError(f"この欄は直接入力できません: {field}")
    v = None if field == "size" else _num(value)        # サイズは文字(9×11×30.2 / φ20×35)
    adj = rec.setdefault("adjust", {})
    old = copy.deepcopy(adj)
    msg = ""
    e = est.estimate(rec)
    if e.get("status") == "SKIP" and field not in ("qty", "actual_cost", "actual_sell"):
        raise ValueError("図面ではないページなので金額を計算していません")
    corr = e.get("corrections") or {}
    k_other = float(corr.get("process", 1.0)) * float(corr.get("global", 1.0))
    mach_calc = float((e.get("machining") or {}).get("calc_yen_per_piece") or 0)
    mat = float((e.get("material") or {}).get("yen_per_piece") or 0)
    outs = float((e.get("outsourcing") or {}).get("yen_per_piece") or 0)
    sub = float((e.get("subcontract") or {}).get("yen_per_piece") or 0)
    from . import partial
    part = partial.on(rec)                  # 部分見積もり中は、部分だけの値として持つ(全体に入れた値は変えない。2026-12-25)
    box, mkey = (adj["partial"], "machining_yen") if part else (adj, "machining_override")

    if field == "size":                      # サイズ(ユーザー 2026-10-24): 読み取りの訂正として fact_edits に残す
        from . import facts
        txt = str(value or "").strip().replace("Φ", "φ").replace("ø", "φ").replace("∅", "φ")
        if txt.startswith("φ"):
            nums = [x for x in txt[1:].replace("×", "x").replace("X", "x").replace("*", "x").split("x") if x.strip()]
            if len(nums) != 2:
                raise ValueError("丸物は「φ外径×長さ」で入れてください(例 φ20×35)")
            ch = facts.apply_patch(rec, {"diameter_mm": nums[0].strip(), "length_mm": nums[1].strip()}, note="一覧でサイズを入力")
        else:
            ch = facts.apply_patch(rec, {"finished_sizes": txt}, note="一覧でサイズを入力")
        from . import store
        store.record_human(rec.get("id") or "", ch)
        return "サイズを直しました" if ch else "変更がありません"

    if field == "qty" and part:             # 部分の個数(部品の数)。空 = 台数 × 1台に使う数
        if v is not None and v < 1:
            raise ValueError("数量は1以上にしてください")
        box.pop("qty", None) if v is None else box.__setitem__("qty", int(v))
    elif field == "qty":
        h = rec.setdefault("header", {})
        orig = rec.setdefault("list_edit_orig", {})
        if "qty" not in orig:
            orig["qty"] = h.get("quantity")
        if v is not None and v < 1:
            raise ValueError("数量は1以上にしてください")
        h["quantity"] = int(v) if v is not None else orig.get("qty")
    elif field in ("cost", "machining_yen"):
        # 上書きに統一(ユーザー 2026-10-25): 図面補正(解析ページの値)は変えず、加工の上書き値 adjust.machining_override を持つ。
        # 見積原価を入れた時は 加工 = 原価 − 材料 − 処理 − 外注 を上書き値にする。空欄・「解析反映」で上書きを消す
        if v is None:
            if box.pop(mkey, None) is None:         # 合計の上書きが無ければ、分類ごとの値を消す
                box.pop("proc_yen", None)
            msg = "加工を解析ページの値に戻しました"
        else:
            target = (v - mat - outs - sub) if field == "cost" else v
            if target < 0:
                raise ValueError(f"見積原価 {v:,.0f} は 材料 {mat:,.0f} + 処理 {outs:,.0f} + 外注 {sub:,.0f} より小さいので合わせられません。"
                                 "材料・処理・外注を直してください")
            box[mkey] = round(target)
            msg = f"加工を {box[mkey]:,} 円(上書き)にしました。「解析反映」で解析ページの値に戻せます"
        if field == "cost":
            _drop_decided(adj, "cost")
    elif field == "drawing_factor":
        if v is not None and v <= 0:
            raise ValueError("図面補正は0より大きい数にしてください")
        adj["drawing_factor"] = float(v) if v is not None else 1.0
    elif field == "material_yen":
        if v is None:
            box.pop("material_yen", None)
        elif part:
            box["material_yen"] = v
        else:
            k_mat = float(corr.get("material", 1.0)) or 1.0
            adj["material_yen"] = round(v / k_mat, 2) if k_mat != 1 else v
    elif field == "subcontract_yen":
        if v is None or v == 0:
            box.pop("subcontract_yen", None)
        else:
            box["subcontract_yen"] = v
    elif field == "outsourcing_yen":
        if v is None:
            box.pop("outsourcing_yen", None)
        else:
            box["outsourcing_yen"] = v
    elif field == "unit_price" and box.get("from_price") not in (None, ""):      # 「売価から」: 売価を決めて、残りを社内の加工へ(原価割れでも保存し、赤で知らせる)
        if v is None:
            box.pop("from_price", None)
            msg = "原価から売価を出す計算に戻しました"
        elif v <= 0:
            raise ValueError("見積売価は0より大きい数にしてください")
        else:
            box["from_price"] = v
            got = est.estimate(rec)
            msg = f"売価 {v:,} 円から割り振りました" + (f"。原価割れ {got['loss']:,} 円" if got.get("loss") else "")
        _drop_decided(adj, "unit_price")
    elif field == "unit_price":
        ro = box if part else adj.setdefault("rule_overrides", {})      # 部分見積もり中は、部分だけの粗利率
        if v is None:
            ro.pop("margin_rate", None)
        else:
            cost = float(e.get("cost_per_piece") or 0)
            cust = float(corr.get("customer", 1.0)) or 1.0
            if v <= 0 or cost <= 0:
                raise ValueError("見積売価は0より大きい数にしてください")
            sp = e.get("cost_split") or {}
            if e.get("margin_rate_out") is not None and sp.get("in"):      # 外注に別の率がある図面: 社内の率だけで合わせる
                left = v / cust - sp["out"] * sp["fo"]
                m = 1 - sp["in"] / left if left > 0 else -1
            else:
                m = 1 - cost * cust / v
            if not (0 <= m < 0.95):
                raise ValueError(f"見積売価 {v:,.0f} だと粗利率が {m*100:.1f}% になります(0〜95%の範囲で入れてください。原価 {cost:,.0f})")
            ro["margin_rate"] = math.floor(m * 10000) / 10000   # 切り下げ: 端数の切り上げ表で入力より上がらないように
            e2 = est.estimate({**rec, "adjust": adj})
            got = e2.get("unit_price")
            msg = f"この図面の粗利率を {m*100:.1f}% にしました" + (f"(端数の切り上げで {got:,} 円)" if got and got != v else "")
        if not part and not ro:
            adj.pop("rule_overrides", None)
        adj.pop("override_unit_price", None)
        _drop_decided(adj, "unit_price")
    elif field in ("actual_cost", "actual_sell"):
        a = rec.setdefault("actual", {})
        if field == "actual_cost":
            a["cost_unit"] = v
        else:
            a["sell"] = {**(a.get("sell") or {}), "unit_price": v}
        a["edited_in_list"] = _now()

    if part and not box.get("proc_yen", True):
        box.pop("proc_yen", None)
    if adj.get("drawing_factor") in (None, 0):
        adj["drawing_factor"] = 1.0
    changed = sorted(k for k in set(old) | set(adj) if old.get(k) != adj.get(k))
    rec.setdefault("adjust_history", []).append({"at": _now(), "by": "user", "fields": changed or [field],
                                                 "old": {k: old.get(k) for k in changed}, "new": {k: adj.get(k) for k in changed},
                                                 "note": f"一覧で {LABEL[field]} = {value}"})
    return msg


def reset(rec: dict) -> None:
    """「戻す」: 一覧・詳細で入れた見積の調整を消し、数量を読み取った値に戻す。実績・仕入れ先候補は残す。"""
    old = copy.deepcopy(rec.get("adjust") or {})
    rec["adjust"] = {**{k: v for k, v in old.items() if k in KEEP_ON_RESET}, "drawing_factor": 1.0}
    orig = rec.pop("list_edit_orig", None) or {}
    if "qty" in orig:
        from . import qty_requote
        if rec.get(qty_requote.FIELD):               # 材料屋の値段も、戻した数量の物に(取ってあればそのまま、無ければ取り直す)
            qty_requote.put(rec, orig["qty"], True)
        rec.setdefault("header", {})["quantity"] = orig["qty"]
    rec.setdefault("adjust_history", []).append({"at": _now(), "by": "user", "fields": sorted(set(old) - set(KEEP_ON_RESET)),
                                                 "old": old, "new": rec["adjust"], "note": "一覧の「戻す」でユーザー入力を消した"})
