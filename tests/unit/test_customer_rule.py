"""客先の決まり: FAXの送り元が最優先。ただし自社・仕入先は客先にしない(2026-12-25)"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import buy_quotes, customers as cu  # noqa: E402


@pytest.fixture()
def ctx(tmp_path, monkeypatch):
    f = tmp_path / "c.yaml"
    f.write_text('customers:\n  - name: 株式会社みほん電機\n  - name: "けずり工業"\n    auto: "2026-12-24T17:00:00"\n', encoding="utf-8")
    monkeypatch.setattr(cu, "FILE", f); monkeypatch.setattr(cu, "_CANON", {"mt": None, "map": {}}); monkeypatch.setattr(cu, "own_names", lambda: {cu.norm("株式会社ことり商会 南営業所"), cu.norm("ことり商会")})
    monkeypatch.setattr(buy_quotes, "_scope_edits", lambda: {"a": {"name": "けずり工業", "aliases": ["ｹｽﾞﾘ"], "scope": {"machining": True}}, "b": {"name": "みほん電機", "scope": {"machining": True}},
                                                             "c": {"name": "しるしなし", "scope": {"machining": False}}, "d": {"name": "両方ある社", "scope": {"machining": True}, "flags": {"customer": True}}})
    return cu.context([("1234567890AB-01", "やまね製鉄株式会社")] * 3 + [("9999999999AB-01", "A社")] * 2)


def rec(c, **h):
    return {"page_kind": "drawing", "provenance": {"input_at": "2026-12-24T18:00:00"}, "header": {"customer": c, **h}, "quality": {}}


def test_roles(ctx):
    assert [cu.role(x, ctx) for x in ("株式会社ことり商会", "ことり商会 南営業所", "けずり工業", "みほん電機", "しるしなし", "両方ある社", "やまね製鉄", "ことり商会(図面: やまね製鉄)")] == ["own", "own", "supplier", None, None, None, None, "own"]


def test_repair(ctx):
    r = rec("株式会社ことり商会 南営業所(図面: やまね製鉄株式会社)")
    assert cu.repair(r, ctx)["to"] == "やまね製鉄株式会社" and r["header"]["fax_from"] == "株式会社ことり商会 南営業所" and "supplier" not in r["header"]
    r = rec("けずり工業", drawing_owner="みほん電機")
    assert cu.repair(r, ctx)["to"] == "株式会社みほん電機" and r["header"]["supplier"] == "けずり工業"
    assert cu.repair(rec("けずり工業", drawing_no="12345 67890 AB-77"), ctx)["to"] == "やまね製鉄株式会社"        # 同じ並びの図番
    r = rec("けずり工業", drawing_no="9999999999AB-02")
    assert cu.repair(r, ctx)["to"] is None and "客先を入れて" in r["quality"]["review_reasons"][0] and r["header"]["customer"] is None
    assert cu.repair(r, ctx) is None                                                                # 2回目は何もしない
    assert cu.repair(rec("けずり工業"), ctx, user=True) is None and cu.repair(rec("やまね製鉄"), ctx) is None
    old = rec("けずり工業"); old["provenance"]["input_at"] = "2026-11-01T00:00:00"
    assert cu.repair(old, ctx) is None
