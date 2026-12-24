"""解析AIが終わった直後に、書き終えた事実ファイルを取り込んでから残りを数える(2026-12-24)"""
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import agent_runner as ar, ai_order as ao, store  # noqa: E402


@pytest.mark.skipif(sys.platform == "win32", reason="sh を使う")
def test_facts_are_collected_before_counting(tmp_path, monkeypatch, capsys):
    exe = tmp_path / "claude"
    exe.write_text("#!/bin/sh\nexit 0\n")
    exe.chmod(0o755)
    logs = ar.DATA / "logs" / "_t_finish"
    left, rests = ["A_p001"], []
    logs.mkdir(parents=True, exist_ok=True)
    try:
        for k, v in {"LOGS": logs, "RUNS": logs / "r.jsonl", "DONE_LOG": logs / "d.jsonl", "_ALT_USE": {"claude": logs / "u.json"}}.items():
            monkeypatch.setattr(ar, k, v)
        monkeypatch.setattr(ao, "FILE", tmp_path / "o.json")
        monkeypatch.setattr(ao, "rest", lambda *a, **k: rests.append(a))
        monkeypatch.setattr(ar, "_STATE", {"proc": None, "run": None, "engine": "low", "alt": "claude"})
        monkeypatch.setattr(ar, "status", lambda lite=False: {"running": False})
        monkeypatch.setattr(ar, "find_claude", lambda c=None, n=None: str(exe))
        monkeypatch.setattr(ar, "ai_dir", lambda c=None: tmp_path)
        monkeypatch.setattr(ar, "COLLECT", left.clear)
        monkeypatch.setattr(ar.ai_usage, "FILE", logs / "use.jsonl")
        monkeypatch.setattr(ar.ai_usage, "preflight", lambda c, e: None)
        monkeypatch.setattr(store, "todo_pages", lambda: list(left))
        monkeypatch.setattr(store, "recalc_all", lambda *a, **k: None)
        monkeypatch.setattr(store, "note_ai_finished", lambda *a: None)
        monkeypatch.setattr(store, "_page_path", lambda p: p)
        monkeypatch.setattr(store, "sweep", lambda: {"moved": [], "back": []})
        r = ar.start("試験", ["A_p001"])
        assert r["started"], r
        for _ in range(100):
            if (logs / "d.jsonl").exists() and not ar._STATE.get("engine"):
                break
            time.sleep(0.05)
        assert '"done": ["A_p001"]' in (logs / "d.jsonl").read_text(encoding="utf-8")
        time.sleep(0.2)
        u = json.loads((logs / "use.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        assert u["done"] == ["A_p001"] and u["tokens"] is None and not u["warn"]           # 記録が見つからない時は 0 と書かない
        assert not rests and "読めずに" not in capsys.readouterr().out
    finally:
        import shutil
        shutil.rmtree(logs, ignore_errors=True)
