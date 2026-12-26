"""太い丸物の加工費の倍率・銅と青銅の材料(2026-12-26 赤字を防ぐ補正)"""
import copy
import io

import pytest

from quote import corr_book as cb
from quote.estimate import Estimator
from quote.normalize import Catalog


def rec(d, pm="lathe", grade="SS400"):
    return {"id": "x", "page_kind": "drawing", "quote_target": True, "header": {"quantity": 2}, "material": {"grade": grade, "supply_code": "ROUND_MIGAKI"}, "dimensions": {"diameter_mm": d, "length_mm": 50, "finished_sizes": [50, d, d]},
            "features": {"setups_estimated": 2}, "process_main": pm, "precision_class": "general", "adjust": {"material_source": "calc"}}


def test_only_thick_round_parts_go_up():
    a = Estimator()
    a.corr, a.stock = {"margin_rate": .2}, {}
    b = copy.copy(a)
    b.corr = {"margin_rate": .2, "by_dia": {"24": 1.6, "40": 1.9}}
    for d, k in ((23.9, 1), (24, 1.6), (39, 1.6), (40, 1.9), (100, 1.9)):
        x, y = a.unit_price(rec(d), 2), b.unit_price(rec(d), 2)
        assert y["machining"]["yen_per_piece"] == pytest.approx(x["machining"]["yen_per_piece"] * k, abs=1) and y["material"]["yen_per_piece"] == x["material"]["yen_per_piece"]
    assert b.unit_price(rec(30, "mill"), 2)["unit_price"] == a.unit_price(rec(30, "mill"), 2)["unit_price"]


def test_excel_round_trip():
    from openpyxl import load_workbook
    base = {"corr": {"margin_rate": .2}, "ptimes": {}}
    d = cb.with_values(base, {"dia|24": 1.6, "dia|40": 1.9})
    r = cb.parse(cb.to_xlsx(d, True, Estimator()), False, base=base)
    assert r["data"]["corr"]["by_dia"] == {"24": 1.6, "40": 1.9} and not r["bad"]
    wb = load_workbook(io.BytesIO(cb.to_xlsx(base, True, Estimator())))      # 区切りを変えて、キーの欄を空にした行
    ws = wb.worksheets[0]
    row = next(r for r in ws.iter_rows(min_row=5) if r[8].value == "dia|24")
    row[1].value, row[2].value, row[8].value = "φ30以上", 1.4, None
    b = io.BytesIO()
    wb.save(b)
    assert cb.parse(b.getvalue(), False, base=base)["data"]["corr"]["by_dia"] == {"30": 1.4}


def test_copper_and_bronze_have_price():
    c = Catalog()
    assert c.grade("BC3").code == "CAC403" and c.grade("BC6").code == "CAC406" and c.grade("C1100").code == "C1100"
    for g in ("C1100", "CAC403", "CAC406"):
        e = Estimator()
        e.stock = {}
        assert e.unit_price(rec(30, grade=g), 2)["material"]["yen_per_piece"] > 0


def _pair(corr=None, ptimes=None, **r):
    a = Estimator()
    a.corr, a.stock, a.ptimes = {"margin_rate": .2}, {}, {}
    b = copy.copy(a)
    b.corr, b.ptimes = {"margin_rate": .2, **(corr or {})}, {"base": ptimes or {}}
    x = {**rec(30), **r}
    return a.unit_price(x, 2), b.unit_price(x, 2)


def test_thin_ring_and_bar_as_is_do_not_go_up():
    dims = {"diameter_mm": 32, "length_mm": 5, "finished_sizes": [5, 32, 32]}
    a, b = _pair({"by_dia": {"24": 1.6}}, dimensions=dims)
    assert a["unit_price"] == b["unit_price"]
    e = Estimator()
    e.corr = {"by_dia": {"24": 1.6}}
    r = rec(28)
    r["dimensions"].update(length_mm=600, finished_sizes=[28, 28, 600])
    e.stock = {"migaki": {"on": True, "ld": 3, "steps": True}}
    assert e.corrections(r)["size"] == 1.0
    e.stock = {}
    assert e.corrections(r)["size"] == 1.6


def test_price_curve_is_smooth_and_never_turns_over():
    e = Estimator()
    e.corr = {"by_price": {"1500": 1.0, "3000": 1.4}}
    f = [e._price_factor(p) for p in range(100, 9000, 50)]
    assert f[0] == 1.0 and f[-1] == 1.4 and e._price_factor(2121.3) == pytest.approx(1.2, abs=.001)
    p = [x * k for x, k in zip(range(100, 9000, 50), f)]
    assert p == sorted(p)
    a, b = _pair({"by_price": {"1": 1.5}})
    assert b["machining"]["yen_per_piece"] == pytest.approx(a["machining"]["yen_per_piece"] * 1.5, abs=1) and b["corrections"]["price"] == 1.5
    assert _pair()[1]["corrections"]["price"] == 1.0


def test_geo_cap_and_bore():
    def mins(u, name):
        return sum(i["minutes"] for i in u["machining"]["items"] if i["name"].startswith(name))
    f = {"setups_estimated": 2, "geometric_tolerances": [{"value_mm": .05}] * 3, "holes": [{"kind": "reamer", "dia_mm": 20, "depth_mm": 10, "count": 1}, {"kind": "reamer", "dia_mm": 8, "depth_mm": 10, "count": 1}]}
    a, b = _pair(ptimes={"geo_tol_each": 5, "geo_tol_max": 5, "bore_each": 10}, features=f)
    assert mins(a, "幾何公差") == pytest.approx(mins(b, "幾何公差") * 3, abs=.05)
    k = mins(a, "リーマ") / 4
    assert mins(b, "リーマ") == pytest.approx(k * 12, abs=.1)


def test_price_rows_round_trip():
    base = {"corr": {"margin_rate": .2}, "ptimes": {}}
    d = cb.with_values(base, {"price|1500": 1.0, "price|3000": 1.4})
    assert d["corr"]["by_price"] == {"1500": 1, "3000": 1.4}
    assert cb.parse(cb.to_xlsx(d, True, Estimator()), False, base=base)["data"]["corr"]["by_price"] == {"1500": 1, "3000": 1.4}
