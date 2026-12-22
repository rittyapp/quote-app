"""「自動入力の準備」: テックス入力(簡易自動入力)用 JSON の形(ユーザー指示 2026-10-23)。"""
import json

import pytest

from quote import techs_export as te


def _rec(**kw):
    r = {"id": "x_p001", "header": {"drawing_no": "Z0095-10-011", "part_name": "シューターシリンダヒンジ", "quantity": 1},
         "material": {"grade": "POM"}, "process_main": "mill",
         "surface": {"code": "ALUMITE"}, "heat_treatment": {"code": "QUENCH"},
         "estimate": {"qty": 2, "unit_price": 9650, "cost_per_piece": 7706, "material": {"yen_per_piece": 1106},
                      "machining": {"yen_per_piece": 6300}, "outsourcing": {"yen_per_piece": 300}}}
    r.update(kw)
    return r


def test_row_follows_user_rules(tmp_path):
    cfg = {**te.config(), "output_dir": str(tmp_path)}
    res = te.export([_rec(), _rec(adjust={"decided": {"unit_price": 9000, "cost": 7500}}, dimensions={"tolerance": "0.05"})], cfg)
    a, b = json.loads(open(res["files"][0], encoding="utf-8").read())["明細"]
    assert "区分" not in a and "状態" not in a and "金額" not in a
    assert a["材質"] == "ジュラコンPOM" and a["数量"] == 2 and a["公差"] == "0.1"           # 公差が無ければ 0.1
    assert a["材料費単価"] == 1106 and a["加工費単価"] == 6300 and a["処理費単価"] == 300 and "外注費単価" not in a   # 2026-10-24: 加工は加工費単価
    assert a["備考"].startswith("mill+") and "アルマイト" in a["備考"]
    assert b["単価"] == 9000 and b["加工費単価"] == 7500 - 1106 - 300 and b["公差"] == "0.05"   # 人が決めた原価・図面の公差が優先
    res2 = te.export([_rec(adjust={"subcontract_yen": 1200})], cfg)                     # 外注費は人が入れた時だけ
    a2 = json.loads(open(res2["files"][0], encoding="utf-8").read())["明細"][0]
    assert a2["外注費単価"] == 1200 and a2["加工費単価"] == 6300


def test_grade_fallback_and_unresolved():
    cfg = te.config()
    assert te.resolve_grade("SCM435", cfg)[0] == "SCM440"
    assert te.resolve_grade("SUS430", cfg)[0] == "SUS304"
    assert te.resolve_grade("SKD61", cfg)[0] == "SKD11"
    assert te.resolve_grade("C1100", cfg)[0] == "快削真中"
    assert te.resolve_grade("A6061", cfg)[0] == "A7075"
    assert te.resolve_grade("SS400", cfg) == ("SS400", None)
    u = te.unresolved([_rec(material={"grade": "アクリル"}), _rec(material={"grade": "SS400"})], cfg)
    assert [x["grade"] for x in u] == ["アクリル"]


def test_split_only_over_999(tmp_path):
    cfg = {**te.config(), "output_dir": str(tmp_path)}
    assert len(te.export([_rec() for _ in range(60)], cfg)["files"]) == 1
    with pytest.raises(ValueError):
        te.export([_rec()], {**cfg, "output_dir": ""})
