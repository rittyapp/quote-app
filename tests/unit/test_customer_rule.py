"""客先の決め方: FAXの会社 / 図枠の会社 のどちらを客先にするか、会社ごとに お客様・仕入先(2026-12-25)"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import buy_quotes, customers as cu  # noqa: E402


@pytest.fixture(autouse=True)
def files(tmp_path, monkeypatch):
    f = tmp_path / "c.yaml"
    f.write_text('customers:\n  - name: 株式会社みほん電機\n  - name: "けずり工業"\n    auto: "2026-12-24T17:00:00"\n', encoding="utf-8")
    monkeypatch.setattr(cu, "FILE", f)
    monkeypatch.setattr(cu, "RULE_FILE", tmp_path / "rule.json")
    monkeypatch.setattr(cu, "_CANON", {"mt": None, "map": {}})
    monkeypatch.setattr(cu, "own_names", lambda: {cu.norm("株式会社ことり商会 南営業所"), cu.norm("ことり商会")})
    monkeypatch.setattr(buy_quotes, "_scope_edits", lambda: {"a": {"name": "けずり工業", "aliases": ["ｹｽﾞﾘ"], "scope": {"machining": True}}, "b": {"name": "みほん電機", "scope": {"machining": True}},
                                                             "c": {"name": "しるしなし", "scope": {"machining": False}}, "d": {"name": "両方ある社", "scope": {"machining": True}, "flags": {"customer": True}}})


def rec(c, at="2026-12-26T09:00:00", **h):
    return {"page_kind": "drawing", "provenance": {"input_at": at}, "header": {"customer": c, **h}, "quality": {}}


def test_roles_and_company_setting():
    names = ("株式会社ことり商会", "ことり商会 南営業所", "けずり工業", "みほん電機", "しるしなし", "両方ある社", "ことり商会(図面: やまね製鉄)")
    assert [cu.role(x, cu.context()) for x in names] == ["own", "own", "supplier", None, None, None, "own"]
    cu.rule_save({"companies": {"けずり工業": "customer", "しるしなし": "supplier", "株式会社ことり商会": "customer"}})
    assert [cu.role(x, cu.context()) for x in ("けずり工業", "しるしなし", "ことり商会")] == [None, "supplier", None]
    cu.rule_save({"companies": {"けずり工業": ""}})
    assert cu.role("けずり工業", cu.context()) == "supplier" and set(cu.rule()["companies"]) == {"しるしなし", "株式会社ことり商会"}
    with pytest.raises(ValueError):
        cu.rule_save({"first": "x"})


def test_fax_is_customer_and_frame_is_only_a_class():
    r = rec("やまね製鉄", fax_from="みなと精機", drawing_owner="やまね製鉄")              # AI が図枠の会社を客先に書いた
    assert cu.decide(r, cu.context()) and r["header"]["customer"] == "みなと精機" and r["header"]["drawing_owner"] == "やまね製鉄"
    assert not cu.decide(r, cu.context())                                                 # 2回目は何もしない
    assert not cu.decide(rec("みなと精機", fax_from="みなと精機"), cu.context())
    r = rec("けずり工業", fax_from="けずり工業", drawing_owner="やまね製鉄")
    assert cu.decide(r, cu.context()) and r["header"]["customer"] is None and r["customer_rule"]["supplier"] == "けずり工業"
    assert "客先を入れて" in r["quality"]["review_reasons"][0]
    cu.rule_save({"companies": {"けずり工業": "customer"}})                               # 設定を変えたら、解析し直さずに決め直す
    assert cu.decide(r, cu.context()) and r["header"]["customer"] == "けずり工業" and not r["quality"]["review_reasons"]


def test_switches():
    cu.rule_save({"first": "frame"})
    r = rec("みなと精機", fax_from="みなと精機", drawing_owner="やまね製鉄")
    assert cu.decide(r, cu.context()) and r["header"]["customer"] == "やまね製鉄"
    cu.rule_save({"first": "fax"})
    assert cu.decide(r, cu.context()) and r["header"]["customer"] == "みなと精機"
    cu.rule_save({"other": "frame"})
    r = rec("ことり商会(図面: やまね製鉄)")
    assert cu.decide(r, cu.context()) and r["header"]["customer"] == r["header"]["drawing_owner"] == "やまね製鉄"
    cu.rule_save({"other": "keep"})
    assert cu.decide(r, cu.context()) and r["header"]["customer"] == "ことり商会"


def test_human_and_old_drawings_are_untouched():
    assert not cu.decide(rec("けずり工業"), cu.context(), user=True)
    assert not cu.decide(rec("けずり工業", at="2026-12-24T18:00:00"), cu.context())


def test_undo_the_morning_fix():
    fx = {"from": "けずり工業", "to": "やまね製鉄", "why": "図面の表題欄", "at": "2026-12-25T11:45:00"}
    r = rec("やまね製鉄", at="2026-12-24T18:00:00"); r["customer_fix"] = dict(fx)
    assert cu.undo_fix(r) and r["header"] == {"customer": "けずり工業", "drawing_owner": "やまね製鉄"} and not cu.undo_fix(r) and not cu.decide(r, cu.context())
    r = rec("人が入れた社"); r["customer_fix"] = {**fx, "to": None, "why": "x"}; r["quality"] = {"review_reasons": ["客先が分からない(…)", "ほか"]}
    assert cu.undo_fix(r, user=True) and r["header"]["customer"] == "人が入れた社" and r["quality"]["review_reasons"] == ["ほか"]


def test_view():
    v = cu.rule_view([{"customer_raw": "けずり工業", "fax_from": "けずり工業"}, {"customer_raw": "みなと精機(図面: やまね製鉄)"}])
    assert [(c["name"], c["n"], c["auto"]) for c in v["companies"]] == [("けずり工業", 1, "supplier"), ("みなと精機", 1, "customer")]
