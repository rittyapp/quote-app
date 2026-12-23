"""解析AIが読んでいる途中で、人が SKIP にした時(2026-12-23)"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import ai_tools, store  # noqa: E402


@pytest.fixture()
def page(tmp_path, monkeypatch):
    w = tmp_path / "w"
    monkeypatch.setattr(ai_tools, "WORK", w)
    monkeypatch.setattr(ai_tools, "DONE", tmp_path / "d")
    p = w / "a" / "a_p001.json"
    (p.parent / "_作業用").mkdir(parents=True)
    p.write_text(json.dumps({"id": "a_p001", "extraction": {"status": "TODO"}, "header": {}, "quality": {}}), encoding="utf-8")
    f = p.parent / "_作業用" / "a_p001_facts.json"

    def facts():
        f.write_text(json.dumps({"quote_target": True, "header": {"drawing_no": "AB-1"}}), encoding="utf-8")
        return str(f)
    return p, facts


def _edit(p, fn):
    r = json.loads(p.read_text(encoding="utf-8"))
    fn(r)
    p.write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")


def test_ai_does_not_undo_skip(page):
    p, facts = page
    f = facts()
    _edit(p, lambda r: store.set_status(r, "SKIP"))
    assert "SKIP" in ai_tools.put("a_p001", f, True) and "次のページ" in ai_tools.page_info("a_p001")
    r = json.loads(p.read_text(encoding="utf-8"))
    assert r["quote_target"] is False and r["extraction"]["status"] == "SKIP" and not r["header"]
    assert not list((p.parent / "_作業用").iterdir())                      # そのページの一時ファイルは片付ける


def test_skip_between_first_save_and_fix(page):
    p, facts = page
    ai_tools.put("a_p001", facts(), True)
    _edit(p, lambda r: (r["extraction"].update(at="2026-01-01T00:00:00"), store.set_status(r, "SKIP")))
    assert "SKIP" in ai_tools.put("a_p001", facts(), True)


def test_reanalyze_after_skip_is_written(page):
    """SKIP の後で TODO に戻した図面は、今までどおり書ける"""
    p, facts = page
    _edit(p, lambda r: store.set_status(r, "SKIP"))
    _edit(p, lambda r: (r["extraction"].update(status="TODO"), r.update(quote_target=None, skip_reason=None)))
    assert "保存しました" in ai_tools.put("a_p001", facts(), True)
    _edit(p, lambda r: r.update(quote_target=False))                       # AI が自分で「見積しない」とした物の手直しも書ける
    assert "保存しました" in ai_tools.put("a_p001", facts(), True)
