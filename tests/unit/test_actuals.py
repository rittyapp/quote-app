"""実績入力(actual v2)と補正値の提案のテスト"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from quote import actuals  # noqa: E402
from quote.estimate import Estimator  # noqa: E402

EX = ROOT / "examples"


def ex(pid):
    return json.loads((EX / f"{pid}.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def est():
    return Estimator()


def test_legacy_actual_is_normalized():
    a = actuals.normalize(ex("20210325110714234_p005")["actual"])
    assert a["version"] == 2 and a["sell"]["unit_price"] == 39000 and a["sell"]["date"] == "2021-03-23"
    assert a["buy"]["lines"][0]["process"] == actuals.BUNDLE and a["buy"]["lines"][0]["amount"] == 24000


def test_to_store_keeps_compat_keys():
    a = actuals.to_store({"sell": {"unit_price": 5000, "qty": 3, "date": "2026-10-01", "source": "Q1"},
                          "buy": {"lines": [{"cat": "加工", "process": "旋盤", "amount": 2000, "per": "個"},
                                            {"cat": "材料", "process": "材料", "amount": None}]}})
    assert a["unit_price"] == 5000 and a["qty"] == 3 and "2026-10-01" in a["source"]
    assert len(a["buy"]["lines"]) == 1


def test_compare_lot_is_divided_by_qty(est):
    rec = ex("20210325110714234_p006")
    rec["actual"] = actuals.to_store({"sell": {"unit_price": 10000, "qty": 2},
                                      "buy": {"lines": [{"cat": "外注", "process": "熱処理", "amount": 3000, "per": "ロット"}]}})
    c = actuals.compare(est, rec)
    heat = [l for l in c["lines"] if l["group"] == "熱処理"][0]
    assert heat["actual"] == 1500                      # 3000円/ロット ÷ 2個
    assert c["buy_complete"] is False and c["markup_actual"] is None


def test_bundle_compares_material_plus_machining(est):
    rec = ex("20210325110714234_p005")
    c = actuals.compare(est, rec)
    b = [l for l in c["lines"] if l["group"] == actuals.BUNDLE][0]
    m = actuals.model_breakdown(est, rec, 1)["groups"]
    assert b["model"] == pytest.approx(sum(v for k, v in m.items() if k not in ("熱処理", "送料")), abs=2)


def test_summary_suggests_global(est):
    recs = []
    import copy
    est = copy.copy(est); est.corr = {"global": 1, "by_process": {}, "by_customer": {}, "by_material": {}}   # 補正の入っていない状態で比べる
    for pid, price in (("20210225142150447_0015_p001", None), ("20210225142150447_0017_p001", None)):
        r = ex(pid)
        plain = actuals.model_breakdown(est, r, r["header"]["quantity"])["sell_plain"]
        r["actual"] = actuals.to_store({"sell": {"unit_price": round(plain * 0.8), "qty": r["header"]["quantity"], "result": "受注"}})
        recs.append(r)
    s = actuals.summarize(est, recs)
    assert s["sell_ratio_all"] == pytest.approx(0.8, abs=0.01)          # 売値で見ると 0.8 倍
    assert 0 < s["global"] < 0.8                                        # r10.1: 補正は加工費に掛けるので、材料の分だけ強めになる
    import copy
    base = copy.copy(est); base.corr = {"global": 1, "by_process": {}, "by_customer": {}, "by_material": {}}
    e2 = copy.copy(est); e2.corr = {"global": s["global"], "by_process": {}, "by_customer": {}, "by_material": {}}
    for r in recs:                                                      # その補正を入れると、計算の原価×販売係数 ≒ 実績売値
        u = e2.unit_price(r, r["header"]["quantity"])
        assert u["cost_per_piece"] * est.rules["sell_factor"] == pytest.approx(r["actual"]["sell"]["unit_price"], rel=0.06)
    assert s["by_customer"][recs[0]["header"]["customer"]]["relative"] == pytest.approx(1.0, abs=0.01)
    recs[0]["actual"]["sell"]["result"] = "失注"
    assert actuals.summarize(est, recs)["n_used_for_sell"] == 1


def test_export_for_ai(tmp_path, est):
    p = actuals.export_for_ai(est, [ex("20210325110714234_p005"), ex("20210325110714234_p006")], {2021: 1.2}, tmp_path)
    d = json.loads(p.read_text(encoding="utf-8"))
    assert d["n_actuals"] == 2 and "facts" in d["rows"][0] and (tmp_path / "実績データ_for_AI.md").exists()
