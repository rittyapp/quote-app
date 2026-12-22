"""読み取りAIの様子(最新のログ1行・最近の動き・止まっていないか・読み終えたページ数)。"""
import json
import os
import time

from quote import agent_runner as ar


def test_status_shows_latest_line_and_progress(tmp_path, monkeypatch):
    logs = tmp_path / "logs"; logs.mkdir()
    work = tmp_path / "work"; (work / "A").mkdir(parents=True)
    (work / "A" / "A_p001.json").write_text(json.dumps({"extraction": {"status": "DONE"}}), encoding="utf-8")
    (work / "A" / "A_p002.json").write_text(json.dumps({"extraction": {"status": "TODO"}}), encoding="utf-8")
    log = logs / "agent_x.log"
    log.write_text("\x1b[0m\r\n> build · deepseek\r\n→ Read 【6】DATA/見積もり依頼.md\r\n$ python run.py check\r\nOK\r\n", encoding="utf-8")
    runs = logs / "agent_runs.jsonl"
    runs.write_text(json.dumps({"started_at": "t1", "pages": ["A_p001", "A_p002"], "log": "logs/agent_x.log",
                                "pid": os.getpid(), "event": "start"}) + "\n", encoding="utf-8")
    monkeypatch.setattr(ar, "DATA", tmp_path); monkeypatch.setattr(ar, "WORK", work); monkeypatch.setattr(ar, "RUNS", runs)
    monkeypatch.setattr(ar, "_STATE", {"proc": None, "run": None}); ar._DONE_CACHE.update(key=None)
    s = ar.status()
    assert s["running"] and s["state"] == "working"          # 起動し直した後でも、プロセスが生きていれば作業中
    assert s["latest"] == "OK"
    assert s["actions"] == ["→ Read 【6】DATA/見積もり依頼.md", "$ python run.py check"]
    assert {k: v for k, v in s["progress"].items() if k != "todo_left"} == {"done": 1, "total": 2, "last_page": "A_p001"}
    ar._SEEN[str(log)] = (log.stat().st_size, time.time() - 1000)   # 大きさが1000秒変わっていない
    assert ar.status()["state"] == "stalled"                  # ログが長く増えない
    with log.open("a", encoding="utf-8") as f:
        f.write("→ Read x.png\n")
    assert ar.status()["state"] == "working"                  # 増えたら(更新日時が古いままでも)作業中に戻る


def test_status_error_line(tmp_path, monkeypatch):
    logs = tmp_path / "logs"; logs.mkdir()
    (logs / "agent_y.log").write_text("\x1b[91mError: \x1b[0mUnauthorized\n", encoding="utf-8")
    runs = logs / "agent_runs.jsonl"
    runs.write_text(json.dumps({"started_at": "t", "log": "logs/agent_y.log", "returncode": 1, "event": "end"}) + "\n", encoding="utf-8")
    monkeypatch.setattr(ar, "DATA", tmp_path); monkeypatch.setattr(ar, "RUNS", runs); monkeypatch.setattr(ar, "_STATE", {"proc": None, "run": None})
    s = ar.status()
    assert s["state"] == "error" and s["error_summary"] == "Error: Unauthorized"
