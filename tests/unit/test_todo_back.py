import pytest
from quote import store

def test_todo_back_to_ok_after_analysis():
    rec = {"extraction": {"status": "TODO", "by": "x", "reanalyze": {"from_status": "DONE", "from_by": "ai1"}},
           "reanalyze_history": [{"from_status": "DONE", "from_by": "ai1", "comment": "c"}], "quality": {}}
    h = store.set_status(rec, "OK")
    assert rec["extraction"]["status"] == "DONE" and rec["extraction"]["by"] == "ai1"
    assert "reanalyze" not in rec["extraction"] and rec["quality"]["status"] == "OK" and h["new"] == "OK"

def test_todo_back_needs_review_from_folder_return():
    rec = {"extraction": {"status": "TODO", "reanalyze": {"from_status": "DONE"}}, "quality": {}}
    store.set_status(rec, "NEEDS_REVIEW")
    assert rec["extraction"]["status"] == "DONE"

def test_never_analyzed_refused():
    with pytest.raises(ValueError):
        store.set_status({"extraction": {"status": "TODO"}, "quality": {}}, "OK")
