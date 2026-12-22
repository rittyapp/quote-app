import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from quote.export_flat import EXTRA, FIXED, columns_for, record_to_row, to_txt  # noqa: E402
from quote.machining_time import estimate_machining  # noqa: E402
from quote.material_pricing import compute_material_price  # noqa: E402
from quote.normalize import Catalog, sort_sizes, weight_g  # noqa: E402
from quote.schema import DrawingRecord, load_record  # noqa: E402

GOLDEN = ROOT / "tests" / "golden" / "AB010.json"


@pytest.fixture(scope="module")
def cat():
    return Catalog()


@pytest.fixture()
def ab010():
    return load_record(GOLDEN)


# ---- サイズ・重量 ----
def test_sizes_sorted_ascending():
    assert sort_sizes([11, 250, 100]) == [11, 100, 250]


def test_weight_matches_user_sample():
    assert weight_g([11, 250, 100], 7.85) == pytest.approx(2158.75)


def test_schema_sorts_sizes_automatically():
    rec = DrawingRecord.model_validate({"dimensions": {"finished_sizes": [11, 250, 100]}})  # 社内サンプルの誤った並び
    assert rec.dimensions.finished_sizes == [11, 100, 250]


def test_schema_rejects_two_sizes():
    with pytest.raises(Exception):
        DrawingRecord.model_validate({"dimensions": {"finished_sizes": [1, 2]}})


def test_schema_keeps_unknown_future_fields(ab010):
    d = json.loads(json.dumps(ab010.model_dump(mode="json")))
    d["features"]["new_future_field"] = {"x": 1}
    d["new_top_level"] = "ok"
    again = DrawingRecord.model_validate(d).model_dump(mode="json")
    assert again["features"]["new_future_field"] == {"x": 1}
    assert again["new_top_level"] == "ok"


# ---- 仕入れ材料(材料列)の正規化 ----
@pytest.mark.parametrize("text,code", [
    ("6F", "HOT_6F"), ("熱間フラットバー4F", "HOT_4F"), ("熱間フラットバー2F", "HOT_2F"),
    ("冷間フラットバー2Fフライス", "COLD_2F"), ("冷間フラットバー切断", "COLD_CUT"),
    ("冷間2F材", "COLD_2F"), ("7H材", "ROUND_GROUND_H7"), ("h7材", "ROUND_GROUND_H7"),
    ("ミガキ", "ROUND_MIGAKI"), ("ミガキ材", "ROUND_MIGAKI"), ("黒皮", "HOT_CUT"),
    ("６Ｆ", "HOT_6F"), ("6面サーフェス研磨", "GRIND_6G"), ("支給", "CUSTOMER"),
])
def test_supply_form_aliases(cat, text, code):
    assert cat.supply_form(text).code == code


def test_supply_form_unknown_is_none(cat):
    assert cat.supply_form("よくわからない材料").code is None
    assert cat.supply_form("").code is None


@pytest.mark.parametrize("text,code", [("SUS-304", "SUS304"), ("ss400", "SS400"), ("A5052P", "A5052"), ("ジュラコン", "POM"), ("MCナイロン", "MCナイロン")])
def test_grade_aliases(cat, text, code):
    assert cat.grade(text).code == code


def test_surface_and_process_aliases(cat):
    assert cat.surface("黒染").code == "KURO"
    assert cat.surface("①黒染").code == "KURO"
    assert cat.process("メッキ").code == "PLATING"
    assert cat.process("小物溶接").code == "WELD_SMALL"
    assert cat.process("焼き入れ").code == "HT_QUENCH"
    assert cat.process("製缶").code == "SEIKAN"
    assert cat.process("樹脂切削").code == "RESIN_MACHINING"


# ---- 材料価格 ----
def test_material_price_reproduces_sample_within_1pct(cat, ab010):
    r = compute_material_price("SS400", "HOT_6F", ab010.weights.stock_g, catalog=cat)
    assert r.status == "OK"
    # r6: k1(6F)=1.0 になり、6面のフライス賃は estimate.py(寸法が要る)で足す。重量だけの旧関数は材料分のみ
    assert r.price_yen == pytest.approx(2.15875 * 135 * 1.6, rel=0.01)


def test_material_price_needs_input_when_k1_unset(cat):
    cat.supply_by_code["COLD_2F"] = {**cat.supply_by_code["COLD_2F"], "k1": {"value": None}}  # 未設定を再現
    r = compute_material_price("SS400", "COLD_2F", 1000, catalog=cat)
    assert r.status == "NEEDS_INPUT" and r.price_yen is None
    assert any("k1" in x for x in r.reasons)


def test_material_price_needs_input_when_base_price_unset():
    c = Catalog()
    c.materials["materials"]["POM"] = {**c.materials["materials"]["POM"], "base_price_yen_per_kg": None}
    r = compute_material_price("POM", "HOT_6F", 1000, catalog=c)
    assert r.status == "NEEDS_INPUT"
    assert any("基準単価" in x for x in r.reasons)


def test_customer_supplied_is_zero(cat):
    r = compute_material_price("SS400", "CUSTOMER", 1000, catalog=cat)
    assert r.price_yen == 0


# ---- 加工時間(特徴数から) ----
def test_machining_needs_input_with_blank_config(ab010):
    # 旧・簡易モデル(machining_time.py)。単位時間が null の設定を渡すと NEEDS_INPUT を返すこと
    blank = {"unit_minutes": {"tap_per_hole": None, "reamer_per_hole": None, "tight_tolerance_each": None, "per_part_base": None},
             "setup_minutes_per_setup": None}
    r = estimate_machining(ab010, blank)
    assert r["status"] == "NEEDS_INPUT"
    assert any("tap_per_hole" in x for x in r["reasons"])
    assert any("setups_estimated" in x for x in r["reasons"])


def test_machining_time_computation(ab010):
    ab010.features.setups_estimated = 2
    cfg = {"unit_minutes": {"tap_per_hole": 2.0, "reamer_per_hole": 5.0, "tight_tolerance_each": 3.0, "per_part_base": 10.0},
           "setup_minutes_per_setup": 30.0, "time_factor": {"default": 1.0, "by_material": {}}}
    r = estimate_machining(ab010, cfg, qty=1)
    assert r["status"] == "OK"
    assert r["per_part_min"] == pytest.approx(7 * 2 + 3 * 5 + 3 + 10)  # 42
    assert r["setup_min"] == 60
    assert r["total_min_for_qty"] == pytest.approx(102)


# ---- TXT(平坦化) ----
def test_flat_row_matches_user_sample_order(ab010):
    row = record_to_row(ab010)
    assert (row["サイズ1"], row["サイズ2"], row["サイズ3"]) == ("11", "100", "250")
    assert row["重さ(g)"] == "2158.75" and row["材料"] == "6F" and row["材料価格(円)"] == "2500"
    assert row["穴数"] == "10" and row["タップ数"] == "7" and row["リーマ数"] == "3"


def test_txt_header_starts_with_19_fixed_columns(ab010):
    head = to_txt(ab010).splitlines()[0].split("\t")
    assert head[:19] == FIXED and len(FIXED) == 19
    assert head[19:19 + len(EXTRA)] == EXTRA


def test_txt_steps_beyond_six_append_columns(ab010):
    from quote.schema import ProcessStep
    ab010.process_steps.append(ProcessStep(seq=6, label="焼入れ"))
    ab010.process_steps.append(ProcessStep(seq=7, label="製缶"))
    cols = columns_for(record_to_row(ab010))
    assert "工程7" in cols and cols.index("工程7") > cols.index("信頼度")


# ---- 校正 ----
def test_calibrate_recovers_k1(cat, tmp_path):
    from calibrate_material import load_rows, suggest
    # 熱間6Fを 基準135円/kg の 5倍 で買った実績を5件
    lines = ["材質\t材料\t重さ(g)\t材料価格(円)"]
    from quote.material_pricing import _k2
    for kg in (1, 2, 3, 4, 5):
        lines.append(f"SS400\t6F\t{kg * 1000}\t{kg * 135 * 5 * _k2(cat, kg)}")   # k2(小口係数)込みの実績
    (tmp_path / "hist.txt").write_text("\n".join(lines), encoding="utf-8")
    res = suggest(load_rows([tmp_path / "hist.txt"]), cat)
    s = res["suggestions"]["HOT_6F"]
    assert s["k1"] == pytest.approx(5.0) and s["n"] == 5 and s["status"] == "calibrated"
