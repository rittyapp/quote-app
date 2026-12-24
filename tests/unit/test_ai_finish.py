"""解析AIが終わった直後に、書き終えた事実ファイルを取り込んでから残りを数える(2026-12-24)"""
import json
import sys
import time
from datetime import datetime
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
        with ar._LOCK:                                                                    # 取り込みなどで待たされている間に、次の作業が始まった
            time.sleep(2.5)
            ar._STATE["run"] = {}
        for _ in range(100):
            if (logs / "d.jsonl").exists() and not ar._STATE.get("engine"):
                break
            time.sleep(0.05)
        assert '"done": ["A_p001"]' in (logs / "d.jsonl").read_text(encoding="utf-8")
        time.sleep(0.2)
        u = json.loads((logs / "use.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        sec = lambda x: datetime.fromisoformat(x).timestamp()  # noqa: E731
        assert sec(u["ended_at"]) - sec(u["started_at"]) <= 1.01                           # 待たされた時間を足さない
        assert u["done"] == ["A_p001"] and u["tokens"] is None and not u["warn"]           # 記録が見つからない時は 0 と書かない
        assert not rests and "読めずに" not in capsys.readouterr().out
    finally:
        import shutil
        shutil.rmtree(logs, ignore_errors=True)


def test_no_free_quota_does_not_start_by_itself(tmp_path, monkeypatch, capsys):
    from quote import ai_order
    monkeypatch.setattr(ao, "FILE", tmp_path / "o.json")
    monkeypatch.setattr(ao, "REST", tmp_path / "r.json")
    monkeypatch.setattr(ao, "_REST", None)
    monkeypatch.setattr(ar, "_STATE", {"proc": None, "run": None})
    monkeypatch.setattr(ar, "status", lambda lite=False: {"running": False})
    monkeypatch.setattr(ar, "_prepare_pages", lambda *a: ["A_p001"])
    monkeypatch.setattr(ar, "find_command", lambda c=None: None)
    ai_order.rest("opencode", time.time() + 600, "Free usage limit reached")
    assert "休み中" in ar.start("取り込み 1ページ")["message"] and "休み中" in ar.start("取り込み 1ページ")["message"]
    out = capsys.readouterr().out
    assert out.count("休み中") == 1 and "Error" not in out
    assert "休み中" not in ar.start("今すぐ解析(OpenCode)")["message"]          # 人が押した時は頼む


@pytest.mark.skipif(sys.platform == "win32", reason="sh を使う")
def test_refused_at_once_is_quota_not_error(tmp_path, monkeypatch, capsys):
    """すぐ断られて終わった時: 枠切れとして休ませる。同じ秒に2回起動しても、ログは別々に残る"""
    exe = tmp_path / "opencode"
    exe.write_text("#!/bin/sh\necho 'Error: Free usage limit reached. Connect a provider'\nexit 1\n")
    exe.chmod(0o755)
    logs = ar.DATA / "logs" / "_t_quota"
    logs.mkdir(parents=True, exist_ok=True)
    import shutil
    try:
        for k, v in {"LOGS": logs, "RUNS": logs / "r.jsonl", "DONE_LOG": logs / "d.jsonl"}.items():
            monkeypatch.setattr(ar, k, v)
        monkeypatch.setattr(ar.ai_usage, "FILE", logs / "use.jsonl")
        monkeypatch.setattr(ar.ai_usage, "preflight", lambda c, e: None)
        monkeypatch.setattr(ao, "FILE", tmp_path / "o.json")
        monkeypatch.setattr(ao, "REST", tmp_path / "r.json")
        monkeypatch.setattr(ao, "_REST", None)
        monkeypatch.setattr(ar, "_ASK", {"pending": False, "reason": "", "at": 0.0})
        monkeypatch.setattr(ar, "_STATE", {"proc": None, "run": None})
        monkeypatch.setattr(ar, "status", lambda lite=False: {"running": False})
        monkeypatch.setattr(ar, "find_command", lambda c=None: str(exe))
        monkeypatch.setattr(ar, "ai_dir", lambda c=None: tmp_path)
        monkeypatch.setattr(ar, "_prepare_pages", lambda *a: ["A_p001"])
        for k, v in {"todo_pages": lambda: ["A_p001"], "recalc_all": lambda *a, **k: None, "note_ai_finished": lambda *a: None, "_page_path": lambda p: p, "sweep": lambda: {"moved": [], "back": []}}.items():
            monkeypatch.setattr(store, k, v)
        for n in (1, 2):
            assert ar.start("今すぐ解析(OpenCode)", ["A_p001"])["started"]
            for _ in range(100):
                if (logs / "use.jsonl").exists() and len((logs / "use.jsonl").read_text().splitlines()) == n:
                    break
                time.sleep(0.05)
            time.sleep(0.3)
        out = capsys.readouterr().out
        assert len(list(logs.glob("agent_2*.log"))) == 2 and ao.rest_until("opencode")
        assert "上限に当たった" in out and "エラーで終わ" not in out and "無駄づかい" not in out
        assert ar.ai_usage.held() == set()
    finally:
        shutil.rmtree(logs, ignore_errors=True)
