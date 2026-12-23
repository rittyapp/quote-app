"""見積エンジン・取り込み・Excel・検査のテスト(v0.3)。python -m pytest -q tests"""
import copy
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from quote.estimate import Estimator, round_price  # noqa: E402
from quote.validate import validate  # noqa: E402

EX = ROOT / "examples"


@pytest.fixture(scope="module")
def est():
    return Estimator()


def ex(pid):
    return json.loads((EX / f"{pid}.json").read_text(encoding="utf-8"))


ALL = sorted(p.stem for p in EX.glob("*_p*.json"))


def test_examples_exist():
    assert len(ALL) >= 34, "examples の見本が無い"


@pytest.mark.parametrize("pid", ALL)
def test_examples_pass_validation(pid):
    assert validate(ex(pid)) == []


@pytest.mark.parametrize("pid", ALL)
def test_estimate_is_deterministic(est, pid):
    a, b = est.estimate(ex(pid)), est.estimate(ex(pid))
    a.pop("computed_at"), b.pop("computed_at")
    assert a == b


def test_6f_material_reproduces_supplier_quote(est):
    """r6: 6F材 = 材料 + 6面のフライス賃。実績 松本商店 2024-01 S50C 6F 15×130×240 @2,600 を再現。
    (旧テストの AB010 材料2,500円は根拠の無い値だった: ユーザー確認 2026-10-22)"""
    rec = copy.deepcopy(ex("心出し治具-モデル_p001"))
    rec["material"]["grade"] = "S50C"
    rec["dimensions"]["finished_sizes"] = [15, 130, 240]
    assert est.material_cost(rec, [])["yen_per_piece"] == pytest.approx(2600, rel=0.02)
    ab = est.material_cost(ex("心出し治具-モデル_p001"), [])          # SS400 6F 11×100×250
    assert 1200 < ab["yen_per_piece"] < 2000 and ab["mill_fee"] > 0


def test_documents_are_skipped(est):
    assert est.estimate(ex("20210226090648468_p001"))["status"] == "SKIP"
    assert est.estimate(ex("CAG0233-00023006P1R2_p001"))["status"] == "SKIP"


def test_more_quantity_is_cheaper_per_piece(est):
    rec = ex("20210225142150447_0020_p001")
    p1 = est.estimate(rec, qty=1)["unit_price"]
    p10 = est.estimate(rec, qty=10)["unit_price"]
    p100 = est.estimate(rec, qty=100)["unit_price"]
    assert p1 > p10 > p100


def test_outsourcing_min_lot(est):
    rec = ex("20210325110714234_p006")         # 高周波 1,000円/個(エジソン熱処理の実績)。229mm=小物なので最低料金・送料なし(r4)
    o = est.outsourcing(rec, 2, [])
    assert o["lot_yen"] == 2000


def test_heat_small_part_no_min_lot(est):
    """ユーザー指示 2026-10-22: 100mm程度の焼入れは1個500円くらい。1000mm以下の部品に 6,000円 を入れない。"""
    import copy as _c
    rec = _c.deepcopy(ex("20200612142606_00001_p001"))   # SCM440 焼入
    rec["dimensions"] = {"unit": "mm", "finished_sizes": [20, 20, 100], "diameter_mm": 20, "length_mm": 100}
    rec["surface"] = {"raw": None, "code": "NONE"}
    o = est.outsourcing(rec, 1, [])
    assert o["lot_yen"] == 500
    rec["dimensions"].update(finished_sizes=[30, 30, 950], diameter_mm=30, length_mm=950)   # 重い物は重量計算(400円/kg)が優先
    assert est.outsourcing(rec, 1, [])["lot_yen"] < 6000
    rec["dimensions"].update(finished_sizes=[60, 60, 1200], diameter_mm=60, length_mm=1200)
    assert est.outsourcing(rec, 1, [])["lot_yen"] >= 6000     # 1000mm超は従来どおり最低料金+送料


def test_drawing_factor_and_override(est):
    rec = ex("20210318132800137_p002")
    base = est.estimate(rec)["unit_price"]
    r2 = copy.deepcopy(rec)
    r2.setdefault("adjust", {})["drawing_factor"] = 1.2
    assert est.estimate(r2)["unit_price"] > base
    r2["adjust"]["override_unit_price"] = 7777
    assert est.estimate(r2)["unit_price"] == 7777


def test_round_price():
    t = [{"below": 2000, "unit": 10}, {"below": 10000, "unit": 50}, {"below": 100000, "unit": 500}, {"below": None, "unit": 1000}]
    assert round_price(1841, t) == 1850 and round_price(7420, t) == 7450 and round_price(38710, t) == 39000 and round_price(120001, t) == 121000


def test_missing_fact_goes_to_review(est):
    rec = ex("20210225142150447_0015_p001")
    rec["features"].pop("setups_estimated")
    e = est.estimate(rec)
    assert e["status"] == "NEEDS_REVIEW" and any("段取り" in r for r in e["reasons"])


def test_unknown_material_needs_input(est):
    rec = ex("20210225142150447_0015_p001")
    rec["material"]["grade"] = "インコネル"
    assert est.estimate(rec)["status"] == "NEEDS_INPUT"


def test_excel_quote(tmp_path, est):
    from openpyxl import load_workbook
    from quote.excel_quote import write_quote
    recs = []
    for pid in ("20210325110714234_p005", "20210325110714234_p006"):
        r = ex(pid)
        r["estimate"] = est.estimate(r)
        recs.append(r)
    p = write_quote(recs, {"customer": "客先D株式会社", "date": "2026-10-21", "staff_code": "KS"}, out_dir=tmp_path)
    assert p.name.startswith("見積_KS26100001")
    wb = load_workbook(p)
    assert wb.sheetnames == ["御見積書", "明細(社内)", "計算根拠"]
    total = sum(r["estimate"]["amount"] for r in recs)
    assert wb["御見積書"]["C13"].value == total
    p2 = write_quote(recs, {"customer": "X", "date": "2026-10-21", "staff_code": "KS"}, out_dir=tmp_path)
    assert "KS26100002" in p2.name                     # 連番


def test_ingest_idempotent(tmp_path):
    import fitz
    from quote.ingest import ingest_pdf
    from quote.server_id import sid
    pdf = tmp_path / "テスト 図面.pdf"
    d = fitz.open()
    d.new_page().insert_text((72, 72), "SUS303 TEST")
    d.new_page()
    d.save(pdf)
    work = tmp_path / "work"
    a = ingest_pdf(pdf, work, move=False)
    b = ingest_pdf(pdf, work, move=False)
    assert len(a) == 2 and a == b
    rec = json.loads(a[0].read_text(encoding="utf-8"))
    assert rec["extraction"]["status"] == "TODO" and rec["provenance"]["base_name"] == "テスト 図面" and rec["id"] == f"テスト 図面_{sid()}_p001"


def test_small_lathe_part_cost_under_1000(est):
    """ユーザー指摘 2026-10-22(r5): EL-24216 φ25×5 SUS303 皿ざぐり+わずかな面取り 6個 → 原価は1,000円を超えない。"""
    from quote.paths import WORK
    f = WORK / "20210820094025056_0002" / "20210820094025056_0002_p001.json"
    rec = json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
    if rec is None:
        pytest.skip("EL-24216 の図面JSONが無い")
    e = est.estimate(rec, 6)
    assert e["cost_per_piece"] < 1000
    assert e["material"]["yen_per_piece"] <= 150


def test_sheet_metal_classes(est):
    """r8: 板金の3分類(板物・曲げ・溶接)が計算でき、曲げ・溶接の分だけ高くなる。展開寸法で材料を取る。"""
    est = copy.copy(est); est.corr = {"global": 1, "by_process": {}, "by_customer": {}, "by_material": {}}   # 補正なしのルールだけで比べる
    base = {"page_kind": "drawing", "quote_target": True, "header": {"quantity": 2},
            "material": {"grade": "SUS304", "supply_code": "SHEET_AS_IS", "shape": "sheet"},
            "surface": {"code": "NONE"}, "heat_treatment": {"code": "NONE"}, "dimensions": {"finished_sizes": [10, 12, 24]},
            "features": {"holes": [{"kind": "tap", "count": 2, "thread": "M3", "dia_mm": 3}], "slot_count": 2,
                         "bend_count": 1, "blank_sizes_mm": [1.5, 19.4, 24]},
            "precision_class": "general", "quality": {"review_reasons": []}}
    flat = est.estimate({**copy.deepcopy(base), "process_main": "sheet_flat"})
    bend = est.estimate({**copy.deepcopy(base), "process_main": "sheet_bend"})
    weld = est.estimate({**copy.deepcopy(base), "process_main": "sheet_weld"})
    assert flat["unit_price"] < bend["unit_price"] < weld["unit_price"]
    assert bend["material"]["stock_dims_mm"][0] == 1.5          # 展開寸法の板厚
    # r10: Z0095 仕入れ原価実績で Z0095-09-034 センサブラケットは 2個で原価合計 1,060円(1個 530円)。
    #      (r9 のユーザー確認値 2個 約1,010円/個 は実績より高かった)±35% に入ること
    assert bend["process_label"] == "板金曲げ" and 530 * 0.65 <= bend["cost_per_piece"] <= 530 * 1.35
    b10 = est.estimate({**copy.deepcopy(base), "process_main": "sheet_bend"}, 10)
    assert b10["cost_per_piece"] < bend["cost_per_piece"]       # 数が多いほど1個は安い
