"""在庫の丸棒の価格表・旋盤の設定(2026-12-25)。値は作り物"""
import copy
import io
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import estimate, price_lock, stock  # noqa: E402

V = {"on": True, "dia_add": 1, "len_add": 10, "grades": [{"grade": "S45C", "unit": "m", "prices": {"20": 1000, "22": 1200, "25.4": 2000, "40": 5000}}, {"grade": "SUS304", "unit": "kg", "prices": {"30": 900}}]}


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(stock, "FILE", tmp_path / "stock.json")
    monkeypatch.setattr(stock, "KEEP", tmp_path / "keep")
    stock._C.update(sig=None, val={})


@pytest.fixture
def items(tmp_path, monkeypatch):
    from quote import stock_items as si
    monkeypatch.setattr(si, "FILE", tmp_path / "items.json")
    si._C.update(sig=None, val={})
    return si


def rec(d=20, L=200, g="S45C", **f):
    return {"id": "t", "page_kind": "drawing", "quote_target": True, "process_main": "lathe", "header": {"quantity": 1}, "material": {"grade": g, "supply_code": "ROUND_MIGAKI"},
            "dimensions": {"diameter_mm": d, "length_mm": L}, "features": {"setups_estimated": 1, **f}, "extraction": {"status": "DONE"}, "provenance": {"input_at": "2026-12-20T10:00:00"}}


def est(**kw):
    e = estimate.Estimator()
    e.stock = stock.clean({**V, **kw})
    return e


def turn(r):
    return next(i for i in r["machining"]["items"] if i["name"] == "外径・端面加工")["minutes"]


def test_pick_size_unit_and_limit():
    m = est().unit_price(rec(), 1)["material"]
    assert (m["source"], m["stock"]["dia"], m["yen_per_piece"]) == ("在庫", 22, round(1200 * .21)) and "22" in m["source_label"]
    assert est().unit_price(rec(24), 1)["material"]["stock"]["dia"] == 25.4                       # 中間の直径
    assert est(cut_yen=100, min_yen=2000).unit_price(rec(), 1)["material"]["yen_per_piece"] == 2000
    k = est().unit_price(rec(29, 100, "SUS304"), 1)["material"]["stock"]
    assert k["yen"] == round(k["kg"] * 900)
    for e, r in ((est(max_dia=30), rec(39)), (est(), rec(50)), (est(), rec(20, 200, "SCM435")), (est(on=False), rec())):       # 在庫なし → 今までの計算
        assert e.unit_price(r, 1)["material"]["source"] == "解析"
    b = est(grades=[{"grade": "S45C", "unit": "bar", "bar_mm": 1000, "prices": {"22": 3000}}])
    assert b.unit_price(rec(), 1)["material"]["yen_per_piece"] == 630 and b.unit_price(rec(20, 1200), 1)["material"]["source"] == "解析"


def test_no_table_changes_nothing():
    e = estimate.Estimator()
    a = e.unit_price(rec(), 1)
    e.stock = {}
    assert e.unit_price(rec(), 1) == a and price_lock.snapshot.__name__


def test_human_choice_wins_and_since():
    e = est()
    assert e.unit_price({**rec(), "adjust": {"material_yen": 777}}, 1)["material"]["yen_per_piece"] == 777
    assert e.unit_price({**rec(), "adjust": {"material_source": "calc"}}, 1)["material"]["source"] == "解析"
    assert est(since="2026-12-25T00:00:00").unit_price(rec(), 1)["material"]["source"] == "解析"


def test_suppliers_off(monkeypatch):
    q = {"supplier": "hakudo", "supplier_label": "白銅", "yen": 3000}
    monkeypatch.setattr(estimate, "material_quote_options", lambda r: [q])
    r = rec(60)
    assert est().unit_price(r, 1)["material"]["yen_per_piece"] == 3000
    assert est(no_suppliers=True).unit_price(r, 1)["material"]["source"] == "解析"
    assert est(no_suppliers=True).unit_price({**r, "adjust": {"material_source": "quote"}}, 1)["material"]["yen_per_piece"] == 3000     # 人が選んだ時は使う
    stock.save({**V, "no_suppliers": True})
    from quote import hakudo_auto
    assert not hakudo_auto.config()["enabled"]


def test_long_shaft_keeps_bright_bar():
    m = {"on": True, "ld": 5}
    r = est(migaki=m).unit_price(rec(), 1)
    full = est().unit_price(rec(), 1)
    assert r["material"]["stock"]["dia"] == 20 and r["material"]["stock"]["as_is"] and turn(r) < turn(full) and r["cost_per_piece"] < full["cost_per_piece"]
    for x in (rec(20, 60), rec(21), rec(20, 200, step_count=1), rec(20, 200, grind_cyl_count=1), {**rec(), "precision_class": "precision"}):
        assert not stock.as_is(est(migaki=m), x)
    assert stock.as_is(est(migaki={**m, "steps": True}), rec(20, 200, step_count=1))
    assert stock.as_is(est(on=False, migaki=m), rec(20)) and not stock.as_is(est(on=False, migaki=m), rec(20.5))      # 価格表なしは規格の直径


def test_materials_of_one_drawing():
    r = {**rec(), "process_main": "cut_weld", "materials": [{"name": "軸", "shape": "round", "grade": "S45C", "dia": 20, "len": 90, "qty": 2}, {"name": "板", "shape": "plate", "grade": "SS400", "sizes": [10, 50, 50], "qty": 1}]}
    p = est().unit_price(r, 1)["material"]["parts"]
    assert p[0]["yen"] == 120 and p[0]["source"].startswith("在庫") and p[1]["source"] == "計算"


def test_excel_round_trip_and_bad_cells():
    from openpyxl import load_workbook
    v = stock.clean(V)
    r = stock.parse(stock.to_xlsx(v), v)
    assert r["value"]["items"] == v["items"] and (r["added"], r["changed"], r["removed"], r["bad"]) == (0, 0, 0, [])
    wb = load_workbook(io.BytesIO(stock.to_xlsx(v)))
    ws = wb.active
    row = {(ws.cell(i, 1).value, ws.cell(i, 3).value): i for i in range(3, 9)}
    ws.cell(row["S45C", 20], 5).value, ws.cell(row["S45C", 22], 5).value, ws.cell(row["S45C", 40], 5).value = "1,100円", None, "?"
    for c, x in enumerate(["A5052", "±0.1", 10, 4000, 1300, "円/本", 5, 2], 1):
        ws.cell(8, c).value = x
    b = io.BytesIO()
    wb.save(b)
    r = stock.parse(b.getvalue(), v)
    g = {stock.item_key(x): x for x in r["value"]["items"]}
    assert g["S45C|20"]["price"] == 1100 and g["S45C|22"]["price"] is None and "S45C|40" not in g and len(r["bad"]) == 1
    assert g["A5052|10|±0.1"]["bar_mm"] == 4000 and g["A5052|10|±0.1"]["as_is"] and (r["added"], r["removed"]) == (1, 1)
    with pytest.raises(ValueError):
        stock.parse(b"xx", v)


def test_old_excel_shape():
    """2026-12-25 に配った、横に材質・縦に直径の Excel"""
    from openpyxl import Workbook
    wb = Workbook()
    for r in (["説明"], ["材質", "S45C"], ["単位", "円/本"], ["定尺全長(mm)", 5500], ["切断しろ(mm)", 2], ["直径φ(mm)"], [10, 4000], [20, None]):
        wb.active.append(r)
    b = io.BytesIO()
    wb.save(b)
    x = stock.parse(b.getvalue(), {})["value"]["items"]
    assert [(i["dia"], i["price"], i["bar_mm"], i["unit"], i["kerf_mm"]) for i in x] == [(10, 4000, 5500, "bar", 2)]


def bar(spec, d, price, **k):
    return {"grade": "S45C", "spec": spec, "dia": d, "unit": "bar", "bar_mm": 2000, "price": price, **k}


def test_spec_length_and_waste_per_bar():
    I = [bar("h9", 22, 2000, end_mm=100, kerf_mm=2), bar("h9", 20, 1800), bar("H7", 22, 5000), bar("黒皮", 22, 100), bar("黒皮", 25, 1000, bar_mm=5500, end_mm=300, kerf_mm=5)]
    e = est(grades=None, items=I)
    s = e.unit_price(rec(), 1)["material"]["stock"]
    assert (s["dia"], s["spec"], s["bar_mm"], s["len"]) == (25, "黒皮", 5500, 215) and s["yen"] == round(1000 * 215 / 5200)       # 規格の違う棒は安い方。黒皮は取り代 3mm から
    s = est(grades=None, items=I[:3]).unit_price(rec(), 1)["material"]["stock"]
    assert (s["spec"], s["len"], s["yen"]) == ("h9", 212, round(2000 * 212 / 1900)) and "h9" in est(grades=None, items=I[:3]).unit_price(rec(), 1)["material"]["source_label"]
    with pytest.raises(ValueError, match="2つ"):
        stock.clean({"items": [bar("h7", 10, 1), bar("H7", 10.0, 2)]})
    assert len(stock.clean({"items": [bar("h7", 10, 1), bar("h9", 10, 2), {"grade": "", "dia": ""}]})["items"]) == 2


def test_as_is_needs_matching_fit():
    I = [bar("h9", 20, 1000), bar("h7", 20, 1600), bar("g6", 20, 1800), bar("黒皮", 25, 500)]
    e = est(grades=None, items=I, migaki={"on": True, "ld": 5})
    pick = lambda **d: (lambda r: (r.get("spec"), r["as_is"]))(e.unit_price({**rec(), **d.pop("top", {}), "dimensions": {"diameter_mm": 20, "length_mm": 200, **d}}, 1)["material"]["stock"])      # noqa: E731
    assert pick() == ("h9", True) and pick(tolerance="h7") == ("h7", True) and pick(tolerance="φ20 g6") == ("g6", True)
    assert pick(tolerance="h6") == ("黒皮", False) and pick(tolerance="H7") == ("h9", True)                # H7 は穴。h6 の棒は無い
    p = {"top": {"precision_class": "precision"}}
    assert pick(**copy.deepcopy(p)) == ("黒皮", False) and pick(tolerance="h7", **copy.deepcopy(p)) == ("h7", True)


def test_example_is_shown_but_not_used(items):
    v = stock.view()
    assert not v["saved"] and not v["on"] and stock.load() == {} and stock.current() == {}
    assert len(stock.clean(v)["items"]) == len(v["items"]) and all(x["ref"] and x["price"] for x in v["items"])
    for g in {x["grade"] for x in v["items"]}:
        assert {6, 8, 10, 12, 30, 50} <= {x["dia"] for x in v["items"] if x["grade"] == g}
    r = [x for x in items.view([])["rows"] if x["count"] is not None]
    assert r and all(x["memo"] == "参考例" for x in r) and items.empty() == []
    x = stock.parse(stock.to_xlsx(v), v)["value"]["items"]
    assert all(i["ref"] for i in x)
    items.put(r[0]["key"], {"count": 9})
    assert items.load()["items"][r[0]["key"]]["count"] == 9 and len([x for x in items.view([])["rows"] if x["count"] is not None]) == len(r)


def test_save_history_and_checks():
    stock.save(copy.deepcopy(V), "a")
    assert stock.load()["on"] and stock.history()[0]["n"] == 5 and stock.past(stock.history()[0]["id"])["items"] and stock.view()["names"]
    assert stock.save({**V, "since": "new"})["since"][:4] > "2025"
    for bad in ({"items": [{"grade": "ナゾ合金X9", "dia": 5}]}, {"items": [{"grade": "S45C", "dia": ""}]}, {"grades": [{"grade": "S45C", "unit": "bar", "prices": {"20": 1}}]}, {"dia_add": "abc"}):
        with pytest.raises(ValueError):
            stock.clean(bad)
    with pytest.raises(ValueError):
        stock.past("../stock")


def test_bars_waste_and_cut_minutes():
    g = {"grade": "S45C", "unit": "m", "bar_mm": 1000, "end_mm": 100, "kerf_mm": 3, "cut_min": 2, "setup_min": 5, "prices": {"22": 1000}}
    e = est(grades=[g])                                         # 1個 200+10+3=213mm、使える長さ 900 → 1本から4個
    s = e.unit_price(rec(), 9)["material"]["stock"]
    assert (s["len"], s["per_bar"], s["bars"], s["need_mm"]) == (213, 4, 3, 1917) and s["yen"] == round(1000 * .213 * 1000 / 900)
    it = {i["name"]: i["minutes"] for i in e.unit_price(rec(), 9)["machining"]["items"]}
    assert it["材料取りの段取り"] == 5 and it["材料の切断"] == 2
    assert e.unit_price(rec(20, 900), 1)["material"]["source"] == "解析"                              # 定尺に入らない
    e = est(grades=[g], by_size={"22": {"bar_mm": 2000, "cut_min": 4}})
    s = e.unit_price(rec(), 9)["material"]["stock"]
    assert (s["per_bar"], s["bars"], s["cut_min"]) == (8, 2, 4)
    with pytest.raises(ValueError):
        est(grades=[{**g, "end_mm": 1000}])
    v = stock.clean({**V, "grades": [g], "by_size": {"22": {"bar_mm": 2000}}})
    r = stock.parse(stock.to_xlsx(v), {})["value"]
    assert r["items"] == v["items"] and r["items"][0]["bar_mm"] == 2000


def test_stock_items_count_and_undo(items):
    stock.save({**V, "grades": [{"grade": "S45C", "unit": "m", "bar_mm": 1000, "prices": {"22": 1000, "25": 1500}}]})
    k, b = "S45C|22", {"key": "S45C|22", "per_bar": 4, "qty": 10, "need_mm": 2100, "len": 210, "dia": 22, "grade": "S45C"}
    items.put(k, {"normal": "5", "count": 6, "low": 3, "due": "2026/12/28"}, "a")
    rows = [{"id": "p1", "drawing_no": "X-1", "bars": [b], "input_at": "2026-12-25"}]
    row = lambda: next(x for x in items.view(rows)["rows"] if x["key"] == k)      # noqa: E731
    assert (row()["plan"], row()["left"], row()["due"], row()["warn"]) == (0, 6, "2026-12-28", False)      # 見積だけの図面は数えない
    items.use("p1", "plan", [b])
    assert (row()["count"], row()["plan"], row()["left"]) == (6, 2.5, 3.5)
    items.use("p1", "used", [b])
    assert (row()["count"], row()["plan"], row()["left"]) == (3.5, 0, 3.5)
    items.use("p1", "", None)
    assert row()["count"] == 6
    items.put(k, {"count": 1})
    items.use("p1", "used", [b])                                 # 足りない時は 0 まで。戻すと元の数
    assert row()["count"] == 0
    assert items.empty() == [] and stock.current().get("empty") is None      # チェックが無い間は計算に効かない
    items.flags(True, True)
    assert items.empty() == [k] and stock.current()["empty"] == [k]
    e = estimate.Estimator()
    e.stock = stock.current()
    assert e.unit_price(rec(), 1)["material"]["stock"]["dia"] == 25
    items.use("p1", "", None)
    assert row()["count"] == 1
    for bad in ({"count": "abc"}, {"due": "いつか"}):
        with pytest.raises(ValueError):
            items.put(k, bad)


def test_stock_items_excel(items):
    from openpyxl import load_workbook
    stock.save(V)
    items.put("S45C|22", {"count": 4, "memo": "棚1"})
    wb = load_workbook(io.BytesIO(items.to_xlsx(items.view([])["rows"])))
    ws = wb.active
    i = next(r for r in range(3, ws.max_row + 1) if ws.cell(r, 3).value == 22)
    ws.cell(i, 5).value, ws.cell(i, 10).value, ws.cell(i, 7).value = 7, "-", "2026/12/30"
    ws.cell(i + 1, 5).value = "たくさん"
    b = io.BytesIO()
    wb.save(b)
    r = items.import_xlsx(b.getvalue())
    x = items.load()["items"]["S45C|22"]
    assert r["saved"] == 1 and len(r["bad"]) == 1 and (x["count"], x.get("memo"), x["ordered"]) == (7, None, "2026-12-30")
