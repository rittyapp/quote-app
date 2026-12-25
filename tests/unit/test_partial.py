"""原価の分類・部分見積もり・社内/外注・売価から・部品ごとの加工(2026-12-25)"""
import copy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import list_edit, multi, partial  # noqa: E402
from quote.estimate import Estimator, round_price  # noqa: E402

MATS = [{"name": "ベース", "shape": "plate", "grade": "SS400", "grade_raw": "SS400", "sizes": [3, 100, 200], "qty": 1},
        {"name": "カラー", "shape": "round", "grade": "SS400", "grade_raw": "SS400", "dia": 20, "len": 15, "qty": 2}]


def rec(**k):
    return {"id": "T_p001", "page_kind": "drawing", "quote_target": True, "header": {"drawing_no": "T-1", "quantity": 10}, "material": {"grade": "SS400", "supply_code": "HOT_6F"},
            "dimensions": {"finished_sizes": [18, 100, 200]}, "process_main": "sheet_weld", "features": {"weld_count": 2, "bend_count": 0, "blank_sizes_mm": [3, 100, 200]},
            "surface": {"code": "NONE"}, "heat_treatment": {"code": "NONE"}, "materials": copy.deepcopy(MATS), "quality": {}, "adjust": {}, **k}


@pytest.fixture(scope="module")
def est():
    e = Estimator()
    e.corr = {"global": 1.0, "margin_rate": 0.2}
    return e


def rows(e):
    return {r["key"]: r for r in e["proc_rows"]}


def test_groups_add_up_to_the_whole_price(est):
    for r in (rec(), rec(process_main="lathe+mill", materials=[], dimensions={"diameter_mm": 20, "length_mm": 50}, features={"setups_estimated": 3, "holes": [{"kind": "tap", "thread": "M5", "count": 2}]})):
        a, b = est.estimate(r), partial.compute(est, r, 10)
        assert abs(a["cost_per_piece"] - b["cost_per_piece"]) <= 1 and abs(sum(x["yen"] for x in b["proc_rows"]) - a["machining"]["yen_per_piece"]) <= 3
        assert "partial" not in a and "proc_rows" not in a                    # 何も選んでいない図面は今まで通り


def test_only_the_collar(est):
    """板金にカラーを溶接する図面で、カラーだけ: 溶接も板金も含めず、加工単価だけ入れる"""
    r = rec()
    whole = est.estimate(r)
    msg = partial.edit(est, r, "only", "2")
    v = partial.view(est, r)
    assert "カラー" in msg and v["on"] and v["per"] == 2 and v["qty"] == 20 and [m["excluded"] for m in v["mats"]] == [True, False]
    assert rec_keys(v) == {"common", "lathe"}
    partial.edit(est, r, "yen", "lathe", "800")
    e = est.estimate(r)
    one = partial.view(est, r)["mats"][1]["yen"]
    assert e["qty"] == 20 and e["material"]["yen_per_piece"] == one and rows(e)["lathe"]["yen"] == 800 and e["outsourcing"]["yen_per_piece"] == 0
    assert e["cost_per_piece"] == e["material"]["yen_per_piece"] + e["machining"]["yen_per_piece"] and e["unit_price"] == round_price(e["price_raw"], est.rules["rounding"])
    assert e["partial"]["name"] == "カラー" and "溶接" in e["partial"]["excluded"] and e["partial"]["full_price"] == whole["unit_price"]
    assert partial.suffix({**r, "estimate": e}) == "(部分: カラー)"
    partial.edit(est, r, "off")
    assert est.estimate(r)["unit_price"] == whole["unit_price"]               # 全体の値段はそのまま残っている
    assert r["adjust"]["partial"]["proc_yen"] == {"lathe": 800.0}


def rec_keys(v):
    return {x["key"] for x in v["rows"] if not x["excluded"]}


def test_exclude_weld_and_come_back(est):
    r = rec()
    c0 = est.estimate(r)["cost_per_piece"]
    w = rows(partial.compute(est, r, 10))["weld"]["yen"]
    partial.edit(est, r, "exclude", "weld")
    e = est.estimate(r)
    assert w > 0 and abs(e["cost_per_piece"] - (c0 - w)) <= 2 and e["qty"] == 10
    partial.edit(est, r, "include", "weld")
    assert not partial.on(r) and est.estimate(r)["cost_per_piece"] == c0
    with pytest.raises(ValueError):
        partial.edit(est, r, "exclude", "なにか")


def test_human_whole_values_are_kept_but_not_mixed(est):
    r = rec(adjust={"machining_override": 5000})
    partial.edit(est, r, "exclude", "weld")
    e = est.estimate(r)
    assert e["machining"]["yen_per_piece"] < 5000 and any("5,000" in x for x in e["reasons"])
    list_edit.apply(est, r, "machining_yen", 700)
    assert r["adjust"]["machining_override"] == 5000 and r["adjust"]["partial"]["machining_yen"] == 700 and est.estimate(r)["machining"]["yen_per_piece"] == 700
    list_edit.apply(est, r, "qty", 7)
    assert r["header"]["quantity"] == 10 and est.estimate(r)["qty"] == 7


def test_inside_and_outside_margin(est):
    r = rec()
    partial.edit(est, r, "inout", "weld", "out")
    e = est.estimate(r)
    w = rows(e)["weld"]["yen"]
    assert abs(e["subcontract"]["yen_per_piece"] - w) <= 1 and e["subcontract"]["groups"] == ["溶接"]
    partial.edit(est, r, "margin_out", value="50")
    e2 = est.estimate(r)
    assert abs(e2["price_raw"] - (e["price_raw"] - w / .8 + w / .5)) <= 3 and e2["cost_per_piece"] == e["cost_per_piece"]
    list_edit.apply(est, r, "unit_price", 9000)                                # 外注の率は変えず、社内の率で合わせる
    assert abs(est.estimate(r)["unit_price"] - 9000) <= 100 and r["adjust"]["rule_overrides"]["margin_rate_out"] == .5


def test_from_price_allocates_the_rest(est):
    r = rec()
    partial.edit(est, r, "yen", "weld", "500")
    partial.edit(est, r, "mode", value="price")
    list_edit.apply(est, r, "unit_price", 8000)
    e = est.estimate(r)
    assert e["unit_price"] == 8000 and rows(e)["weld"]["yen"] == 500 and abs(e["cost_per_piece"] - 6400) <= 2 and not e["loss"]
    assert rows(e)["sheet"]["alloc"] and e["tiers"]["1"]["unit_price"] != 8000
    list_edit.apply(est, r, "unit_price", 100)                                # 足りなくても人の値は動かさず、原価割れを知らせる
    e = est.estimate(r)
    assert rows(e)["weld"]["yen"] == 500 and rows(e)["sheet"]["yen"] == 0 and e["loss"] == e["cost_per_piece"] - 100 and e["below_cost"]
    partial.edit(est, r, "mode", value="cost")
    assert "from_price" not in r["adjust"] and est.estimate(r)["unit_price"] > 100


def test_machining_per_part(est):
    r = rec()
    base = est.estimate(r)["machining"]
    r["materials"], bad = multi.clean([{**MATS[0], "process_main": "sheet_flat", "features": {"holes": []}}, {**MATS[1], "process_main": "lathe", "features": {"setups_estimated": 1, "holes": [{"kind": "through", "dia_mm": 10, "count": 1}]}}])
    assert not bad and r["materials"][1]["process_main"] == "lathe"
    e = partial.compute(est, r, 10)
    k = rows(e)
    assert {"lathe@2", "sheet@1", "weld"} <= set(k) and "sheet" not in k and k["lathe@2"]["label"] == "旋盤(カラー)" and base["yen_per_piece"]
    partial.edit(est, r, "only", "2")
    v = partial.view(est, r)
    assert rec_keys(v) == {"common", "lathe@2"}
    assert abs(rows(est.estimate(r))["lathe@2"]["yen"] - k["lathe@2"]["yen"] / 2) <= 1      # 1台に2つ → 1つ分
    partial.after_materials({**r, "materials": []}, r["materials"])
    assert r["adjust"]["partial"] == {"on": False} and "選び直して" in r["quality"]["review_reasons"][0]


def test_margin_in_partial_does_not_touch_the_whole(est):
    r = rec()
    whole = est.estimate(r)["unit_price"]
    partial.edit(est, r, "only", "2")
    list_edit.apply(est, r, "unit_price", 400)
    e = est.estimate(r)
    assert abs(e["unit_price"] - 400) <= 20 and e["partial"]["full_price"] == whole and "rule_overrides" not in r["adjust"] and list_edit.flags(r)["margin"]
    partial.edit(est, r, "margin", value="30")
    assert est.estimate(r)["margin_rate"] == 0.3 and est.estimate(r)["partial"]["full_price"] == whole
    partial.edit(est, r, "off")
    assert est.estimate(r)["unit_price"] == whole


def test_partial_quantity_is_drawing_qty_times_count(est):
    """部分の数量 = 図面の数量 × 図面の中で数えた個数。「含まない」で1種類だけ残した時も同じ"""
    r = rec()
    partial.edit(est, r, "exclude", "m1")
    assert partial.per(r) == 2 and est.estimate(r)["qty"] == 20
    partial.edit(est, r, "per", value="3"); assert est.estimate(r)["qty"] == 30          # 人が数えた数が先
    r = rec(); partial.edit(est, r, "exclude", "weld")
    assert partial.per(r) == 1 and est.estimate(r)["qty"] == 10


def test_global_outside_margin(est):
    r = rec(surface={"code": "NONE"}); partial.edit(est, r, "inout", "weld", "out")
    a = est.estimate(r)["price_raw"]
    e2 = copy.copy(est); e2.corr = {**est.corr, "margin_rate_out": 0.5}
    assert e2.estimate(r)["price_raw"] > a
