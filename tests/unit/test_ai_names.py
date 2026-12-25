"""解析AIの略称(2026-12-22)"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import ai_names as an  # noqa: E402


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(an, "FILE", tmp_path / "n.json")
    monkeypatch.setattr(an, "_D", None)
    monkeypatch.setattr(an, "_MEMO", {})


def test_known_names():
    for raw, want in {"opencode/deepseek-v4.1-flash-free": "oc/ds4.1", "opencode deepseek-v4.1-flash-free(目視・2026-10-22)": "oc/ds4.1", "deepseek-v4.1-flash-free": "oc/ds4.1",
                      "opencode/muse-ember-1.1-free": "oc/ms1.1", "gemini-gemini-3.8-flash": "gm3.8", "Gemini gemini-3.8-flash(今日 2回目)": "gm3.8",
                      "claude-sonnet-5-5": "cs5.5", "Claude Sonnet 5.5": "cs5.5", "Claude Sonnet": "cs", "Claude Opus 5.5(目視・2026-10-21)": "co5.5",
                      "AI": "靴屋の小人", "靴屋の小人": "靴屋の小人", "流用(X_p001)": "流用", None: ""}.items():
        assert an.code(raw) == want, raw


def test_clash_unknown_and_stable(monkeypatch):
    assert [an.code(x) for x in ("gpt-4o", "o4-mini", "gpt-4o-mini")] == ["oa4", "oa4-2", "oa4-3"]
    assert an.code("opencode/cat-jam-free") == "oc/cj"
    monkeypatch.setattr(an, "_D", None); monkeypatch.setattr(an, "_MEMO", {})     # 起動し直しても変わらない
    assert an.code("gpt-4o-mini") == "oa4-3" and an.code("oc/cj") == "oc/cj"
    assert {r["code"] for r in an.table()} == {"oa4", "oa4-2", "oa4-3", "oc/cj", "靴屋の小人"}


def test_data_is_not_changed():
    rec = {"extraction": {"by": "claude-sonnet-5-5"}, "fact_edits": [{"by": "user"}, {"by": "統括AI(Claude)"}]}
    before = json.dumps(rec, ensure_ascii=False)
    m = an.mask_rec(rec)
    assert m["extraction"]["by"] == "cs5.5" and [e["by"] for e in m["fact_edits"]] == ["user", "統括AI(cl)"]
    assert json.dumps(rec, ensure_ascii=False) == before
    d = an.deep({"latest": "> build · deepseek-v4.1-flash-free", "models": ["opencode/deepseek-v4.1-flash-free"]})
    assert d == {"latest": "> build · oc/ds4.1", "models": ["opencode/deepseek-v4.1-flash-free"]}


def test_table_has_one_name_per_model():
    """同じモデルは1行に1つだけ。回数・考える深さ・日付は出さない(2026-12-25)"""
    old = ["claude-sonnet", "Claude sonnet(考える深さ low・今日 1回目)", "Claude Sonnet", "Claude sonnet(考える深さ low・時間指定)", "claude-sonnet(low)"]
    an.FILE.write_text(json.dumps({"codes": {"sonnet": "cs"}, "seen": {"sonnet": {"names": old, "first": "2026-12-22T15:51"}}}), encoding="utf-8")
    for raw in [*old, "Claude sonnet(考える深さ low・今日 9回目)", "opencode deepseek-v4.1-flash-free(目視・2026-10-22)", "opencode/deepseek-v4.1-flash-free", "gemini-gemini-3.8-flash", "Gemini gemini-3.8-flash(今日 2回目)"]:
        an.code(raw)
    t = {r["code"]: r["names"] for r in an.table()}
    assert t["cs"] == ["claude-sonnet"] and t["oc/ds4.1"] == ["opencode/deepseek-v4.1-flash-free"]
    assert all(len(n) == 1 and "回目" not in n[0] for c, n in t.items() if c != an.UNKNOWN)
