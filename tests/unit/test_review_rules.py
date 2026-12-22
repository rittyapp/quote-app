"""2026-12-22 の定期見直しで直した計算と、読み取りの注意"""
import copy
import json
from pathlib import Path

from quote import review
from quote.estimate import Estimator, guess_blank

G = json.loads((Path(__file__).resolve().parents[1] / "golden" / "AB010.json").read_text(encoding="utf-8-sig"))


def _rec(pm, size, grade="SUS304", sup="PLATE", ev=None, **feat):
    r = copy.deepcopy(G)
    r["process_main"] = pm
    r["material"] = {"grade_raw": grade, "grade": grade, "supply_code": sup, "shape": "flat"}
    r["dimensions"] = {"unit": "mm", "finished_sizes": size, "diameter_mm": None, "length_mm": None}
    r["features"] = {"setups_estimated": 1, "holes": [], **feat}
    r["extraction"] = {"status": "DONE", "by": "x", "evidence": ev or {}}
    r["adjust"], r["quality"], r["heat_treatment"], r["surface"] = {}, {}, {"code": "NONE"}, {"code": "NONE"}
    return r


def test_bent_sheet_is_not_a_solid_block():
    r = _rec("sheet_bend", [89, 203, 438], ev={"dimensions": "平面図 438・203、側面図 高さ89・板厚1.5"}, bend_count=5)
    e = Estimator().estimate(r)
    assert e["material"]["yen_per_piece"] < 8000 and any("展開寸法が未入力" in x for x in e["reasons"])
    assert "blank_sizes_mm" not in r["features"]                          # 読み取りの値は書き換えない
    b, _ = guess_blank(_rec("sheet_bend", [30, 50, 100], ev={"dimensions": "t3"}, bend_count=1))
    assert b == [3.0, 74.9, 100.0]
    assert guess_blank(_rec("sheet_bend", [30, 50, 100], bend_count=1, blank_sizes_mm=[3, 75, 100])) is None
    assert guess_blank(_rec("sheet_flat", [8, 50, 100])) is None and guess_blank(_rec("sheet_bend", [3, 50, 100], bend_count=1)) is None


def test_heavy_cut_estimate_has_a_ceiling():
    est = Estimator()
    def m(r):
        return next(i for i in est.estimate(r)["machining"]["items"] if "重切削" in i["name"])
    big = m(_rec("mill", [30, 270, 1750], "A2017", heavy_cut_count=5))
    assert big["unit_min"] <= 15.01 and "抑えた" in big["vol_src"]
    small = m(_rec("mill", [20, 30, 40], "A2017", heavy_cut_count=1))
    assert "抑えた" not in small["vol_src"]
    read = m(_rec("mill", [30, 270, 1750], "A2017", heavy_cut_count=5, heavy_cut_volume_cm3=1000))
    assert read["minutes"] > big["minutes"]                               # 体積を読んであれば、それを使う(上限なし)


def test_fine_holes_without_dia_are_not_edm():
    r = _rec("mill", [10, 40, 60], "A2017", fine_holes=4)
    r["features"]["holes"] = [{"kind": "reamer", "dia_mm": 4, "count": 4}]
    e = Estimator().estimate(r)
    assert not any("放電" in i["name"] for i in e["machining"]["items"]) and not any("細穴" in x for x in e["reasons"])
    r["features"]["fine_holes"] = 6
    assert any("細穴" in x for x in Estimator().estimate(r)["reasons"])
    r["features"]["fine_holes"] = [{"dia_mm": 0.4, "depth_mm": 4, "count": 2}]
    assert any("放電" in i["name"] for i in Estimator().estimate(r)["machining"]["items"])


def test_advice_and_report():
    r = _rec("mill", [10, 40, 60], "A2017", ev={"tolerance": "平行度0.03"}, fine_holes=2, heavy_cut_count=1)
    r["features"]["holes"] = [{"kind": "reamer", "dia_mm": 4, "count": 1, "note": "4H7長穴"}]
    a = " ".join(review.advice(r))
    assert all(x in a for x in ("geometric_tolerances", "slot_count", "fine_holes", "heavy_cut_volume_cm3"))
    ok = _rec("mill", [10, 40, 60], "A2017")
    assert review.advice(ok) == []
    r["page_kind"], r["quote_target"], r["id"] = "drawing", True, "T_p001"
    r["estimate"] = Estimator().estimate(r)
    assert "T_p001" in review.report([r])


def test_rename_reader_is_not_a_new_reading():
    from quote import store
    r = _rec("mill", [10, 40, 60])
    h = store._facts_hash(r)
    r["extraction"].update(by_before="x", by="靴屋の小人", by_note="…")
    assert store._facts_hash(r) == h
