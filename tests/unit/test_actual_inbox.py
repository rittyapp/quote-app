import json
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import actual_inbox as ai, store  # noqa: E402


def test_written_price_goes_to_actual_cost(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ai, "INBOX", tmp_path / "in.jsonl"); monkeypatch.setattr(ai, "DONE", tmp_path / "done.jsonl"); monkeypatch.setattr(ai, "_SEEN", {"sig": None})
    recs = {"A": {"estimate": {"unit_price": 5}}, "B": {"actual": {"version": 2, "cost_unit": 100}}, "C": {"extraction": {"status": "TODO"}}}
    monkeypatch.setattr(store, "find", lambda i: i if i in recs else (_ for _ in ()).throw(KeyError(i)))
    monkeypatch.setattr(store, "load", lambda p: json.loads(json.dumps(recs[p]))); monkeypatch.setattr(store, "save", lambda p, r: recs.__setitem__(p, r))
    lk = threading.Lock()
    assert ai.apply(lk) == {}
    ai.INBOX.write_text("".join(json.dumps({"id": i, "cost": 2800, "text": "8×@2800"}) + "\n" for i in "ABCX") + "こわれた行\n", encoding="utf-8")
    assert ai.apply(lk) == {"ok": 1, "skip": 2, "wait": 1}
    a = recs["A"]
    assert a["actual"]["cost_unit"] == 2800 and a["estimate"] == {"unit_price": 5} and "8×@2800" in a["adjust_history"][-1]["note"]
    assert recs["B"]["actual"]["cost_unit"] == 100                       # 人の値は変えない
    recs["C"]["extraction"]["status"] = "DONE"
    assert ai.apply(lk) == {"ok": 1, "skip": 0, "wait": 0} and ai.apply(lk) == {} and not lk.locked()
    assert "Error" not in capsys.readouterr().out
