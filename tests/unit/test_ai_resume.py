"""起動し直しても、人が選んだAI(Claude など)で残りの図面を続ける(2026-12-24)"""
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import agent_runner as ar, ai_order, ai_usage, store  # noqa: E402


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(ar, "CHOICE", tmp_path / "c.json"); monkeypatch.setattr(ar, "RUNS", tmp_path / "runs.jsonl")
    monkeypatch.setattr(ar, "_STATE", ar._Keep(proc=None, run=None)); monkeypatch.setattr(ar, "_AUTO", {"said": "", "last_try": 0})
    monkeypatch.setattr(ai_order, "load", lambda *a: dict.fromkeys(("mode", "now"), {"claude": "manual", "gemini": "manual", "chatgpt": "manual", "opencode": "auto"}))
    monkeypatch.setattr(ai_order, "overlay", lambda c: c)
    rests, recs, starts = [], [], []
    monkeypatch.setattr(ai_order, "rest", lambda *a: rests.append(a[0])); monkeypatch.setattr(ai_usage, "record", lambda *a: recs.append(a) or {}); monkeypatch.setattr(ai_usage, "held", lambda: set())
    monkeypatch.setattr(ar, "start", lambda why, pages=None, *a: starts.append((why, pages, ar._STATE.get("engine"))) or {"started": True})
    monkeypatch.setattr(ar, "_later", lambda sec, fn: fn())
    last = {}
    monkeypatch.setattr(ar, "status", lambda *a, **k: {"running": False, "last": dict(last)})
    monkeypatch.setattr(ar, "_log_quota", lambda *a: last.get("q"))
    return last, starts, rests


def restart(monkeypatch):
    monkeypatch.setattr(ar, "_STATE", ar._Keep(proc=None, run=None))
    return ar.resume_choice()


def choose():
    ar._STATE.on = True
    ar._STATE["alt"] = "claude"
    ar._STATE["engine"] = "low"


def test_choice_survives_restart_and_is_cleared(env, monkeypatch):
    choose()
    assert restart(monkeypatch) == "claude" and (ar._STATE["engine"], ar._STATE["alt"]) == ("low", "claude")
    ar._STATE["engine"] = None                                                     # 読み終えた・上限など
    assert not ar.CHOICE.exists() and restart(monkeypatch) is None
    choose()
    d = json.loads(ar.CHOICE.read_text()); d["at"] = (datetime.now() - timedelta(days=2)).isoformat(); ar.CHOICE.write_text(json.dumps(d))
    assert restart(monkeypatch) is None and not ar.CHOICE.exists()                 # 古い物は使わない
    ar.CHOICE.write_text("こわれた")
    assert restart(monkeypatch) is None


def test_not_after_stop_button(env, monkeypatch):
    env[0].update(stopped="ボタンで停止(10:00)")
    choose()
    assert restart(monkeypatch) is None


def test_continues_when_restarted_between_runs(env, monkeypatch):
    last, starts, _ = env
    last.update(ended_at=datetime.now().isoformat(), engine="claude")
    monkeypatch.setattr(store, "todo_pages", lambda: ["a", "b"])
    assert ar.auto_resume() is None                                                # ふだんは5分待つ
    choose(); restart(monkeypatch)
    ar.auto_resume()
    assert starts[0][2] == "low"
    restart(monkeypatch); monkeypatch.setattr(store, "todo_pages", lambda: [])
    ar.auto_resume()
    assert ar._STATE["engine"] is None and not ar.CHOICE.exists()


@pytest.mark.parametrize("left,quota,stopped,n,rested", [(["b"], None, None, 1, []), ([], None, None, 0, []), (["a", "b"], None, None, 0, ["claude"]), (["b"], "limit", None, 0, ["claude"]), (["b"], None, "ボタンで停止", 0, [])])
def test_adopted_run_then_rest(env, monkeypatch, left, quota, stopped, n, rested):
    last, starts, rests = env
    choose(); restart(monkeypatch)
    r = {"event": "start", "started_at": datetime.now().isoformat(), "pid": 1, "engine": "claude", "pages": ["a"], "log": "x"}
    ar.RUNS.write_text(json.dumps(r) + "\n")
    alive = iter([True, False])
    monkeypatch.setattr(ar, "_pid_alive", lambda p: next(alive, False)); monkeypatch.setattr(ar, "_todo_now", lambda: left)
    last.update({**r, "q": quota, **({"stopped": stopped} if stopped else {})})
    assert ar.adopt()
    time.sleep(.5)
    assert len(starts) == n and rests == rested and (not starts or starts[0][1:] == (["b"], "low"))
    assert ("end" in ar.RUNS.read_text()) == (not stopped) and (n or not ar.between())


def test_no_update_between_runs(monkeypatch):
    monkeypatch.setattr(ar, "_STATE", {"after": 0})
    assert not ar.between()
    ar._STATE["after"] = time.time() - 60
    assert ar.between()
    ar._STATE["after"] = time.time() - 700
    assert not ar.between()
