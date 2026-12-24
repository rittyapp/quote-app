"""時間を決めて解析(2026-12-24)"""
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import agent_runner as ar, ai_order as ao, ai_usage, ai_window as aw  # noqa: E402


def iso(**k):
    return (datetime.now() + timedelta(**k)).isoformat(timespec="minutes")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(aw, "FILE", tmp_path / "w.json"); monkeypatch.setattr(ao, "FILE", tmp_path / "o.json")
    monkeypatch.setattr(ao, "REST", tmp_path / "r.json"); monkeypatch.setattr(ao, "_REST", None); monkeypatch.setattr(aw, "_T", {"try": 0.0})
    monkeypatch.setattr(ar, "_STATE", {"proc": None, "run": None})
    monkeypatch.setattr(ar, "find_claude", lambda c=None, n=None: "x"); monkeypatch.setattr(ar, "find_command", lambda c=None: "x"); monkeypatch.setattr(ar, "_logged_in", lambda k: True)
    monkeypatch.setattr(ar, "alt_used_today", lambda n: 99)
    did, last = [], {"running": False, "last": {}}
    monkeypatch.setattr(ar, "status", lambda lite=False: last); monkeypatch.setattr(ar, "start", lambda why, p=None, t=None: did.append("start") or {"started": True})
    monkeypatch.setattr(ar, "stop", lambda by: did.append(by)); monkeypatch.setattr(ai_usage, "rows", lambda d: [])
    todo = ["a"]

    def tick():
        aw._T["try"] = 0.0
        return aw.tick(ar, NS(todo_pages=lambda: todo), set)
    return NS(did=did, last=last, tick=tick, todo=todo)


def past(a, b, **k):
    aw._put({"key": "claude", "level": "low", "from": a, "to": b, "started": False, "done": False, **k})


def test_save_checks(env):
    for a, b in ((iso(hours=2), iso(hours=1)), (iso(hours=-3), iso(hours=-1)), ("", ""), (iso(), iso(days=20))):
        with pytest.raises(ValueError):
            aw.save("claude", a, b)
    aw.save("claude", iso(hours=1), iso(hours=6))
    assert aw.now() is None and env.tick() is None and aw.view()["state"] == "wait" and ar.next_ai() == "opencode"      # 始まる前は何も変わらない
    aw.cancel()
    assert aw.view() == {"state": None}
    ao.save(mode={"claude": "off"})
    with pytest.raises(ValueError):
        aw.save("claude", iso(hours=1), iso(hours=6))


def test_runs_only_the_chosen_ai_in_the_window(env):
    aw.save("claude", iso(minutes=-1), iso(hours=5))
    ao.rest("claude", time.time() + 999, "前の休み")
    assert env.tick() == "start" and env.did == ["start"] and ar.next_ai() == "claude"      # 「ボタンだけ」・1日の上限を超えていても
    env.last["running"] = True
    assert env.tick() is None
    env.last["running"] = False
    ao.rest("claude", time.time() + 999, "上限")
    assert env.tick() is None and ar.next_ai() == "opencode"                               # 休み中は、いつもの優先順位
    ao.wake("claude")
    env.last["last"] = {"stopped": "ボタンで停止", "ended_at": datetime.now().isoformat()}
    assert env.tick() is None                                                              # 時間の中で人が止めた
    env.last["last"] = {"stopped": "ボタンで停止", "ended_at": iso(hours=-3)}
    assert env.tick() == "start"
    env.todo.clear()
    assert env.tick() is None


def test_ends_on_time(env):
    past(iso(hours=-5), (datetime.now() + timedelta(seconds=90)).isoformat(), started=True)
    ar._STATE.update(engine="low", alt="claude")
    assert env.tick() is None and not env.did and ar._STATE["engine"] is None and ar.next_ai() == "opencode"     # 終わりの直前は始めない
    past(iso(hours=-5), (datetime.now() + timedelta(seconds=30)).isoformat(), started=True)          # 終わりをまたがない
    env.last.update(running=True, last={"engine": "claude", "started_at": iso(minutes=-5)})
    assert env.tick() == "end" and env.did == ["時間指定の終わり"] and env.tick() is None and aw.view()["state"] == "done"
    past(iso(hours=-5), iso(minutes=-10), started=True)                                    # 終わった後に人がボタンで始めた分は止めない
    env.did.clear()
    assert env.tick() == "end" and not env.did
    assert not ar.stopped_by_user({"stopped": "時間指定の終わりで停止(05:00)"})


@pytest.mark.parametrize("text,want", [
    ("You've hit your session limit · resets 7:30pm (Asia/Tokyo)", "2026-12-24T19:31"), ("You've hit your limit · resets 12am", "2026-12-25T00:01"),
    ("You've hit your weekly limit · resets Fri 5:00am", "2026-12-25T05:01"), ("5-hour limit reached - resets 6pm", "2026-12-25T18:01"),
    ("You've reached your weekly limit. It resets Thu at 5:00am.", "2026-12-31T05:01"), ("hit your limit · resets Dec 25 at 5am", "2026-12-25T05:01"),
    ("hit your limit · resets 6:12pm", "2026-12-24T18:16"), ("You've hit your 5-hour limit · resets 1am (Asia/Tokyo)", "2026-12-25T01:01"), ("Free usage limit reached", None), ("resets 3 times", None)])
def test_reset_time(text, want):
    t = aw.reset_at(text, datetime(2026, 12, 24, 18, 15))
    assert (datetime.fromtimestamp(t).isoformat(timespec="minutes") if t else None) == want
    assert "limit" not in text or ar._quota_hit(text)


@pytest.mark.skipif(sys.platform == "win32", reason="sh を使う")
def test_real_run_is_stopped_at_the_end(tmp_path, monkeypatch, capsys):
    """本当に起動して、終わりの時刻に止まる。1日の回数に数えず、AIも休ませない"""
    import shutil
    from quote import store
    exe = tmp_path / "claude"
    exe.write_text("#!/bin/sh\nsleep 40\n")
    exe.chmod(0o755)
    logs = ar.DATA / "logs" / "_t_window"
    logs.mkdir(parents=True, exist_ok=True)
    rests = []
    try:
        for k, v in {"LOGS": logs, "RUNS": logs / "r.jsonl", "DONE_LOG": logs / "d.jsonl", "_ALT_USE": {"claude": logs / "u.json"}, "COLLECT": None, "_STATE": {"proc": None, "run": None},
                     "find_claude": lambda c=None, n=None: str(exe), "ai_dir": lambda c=None: tmp_path, "_logged_in": lambda k: True, "_prepare_pages": lambda *a: ["A_p001"]}.items():
            monkeypatch.setattr(ar, k, v)
        monkeypatch.setattr(aw, "FILE", tmp_path / "w.json"); monkeypatch.setattr(aw, "_T", {"try": 0.0})
        monkeypatch.setattr(ao, "FILE", tmp_path / "o.json"); monkeypatch.setattr(ao, "REST", tmp_path / "x.json"); monkeypatch.setattr(ao, "_REST", None)
        monkeypatch.setattr(ao, "rest", lambda *a, **k: rests.append(a))
        monkeypatch.setattr(ai_usage, "FILE", logs / "use.jsonl"); monkeypatch.setattr(ai_usage, "preflight", lambda c, e: None)
        for k, v in {"todo_pages": lambda: ["A_p001"], "recalc_all": lambda *a, **k: None, "note_ai_finished": lambda *a: None, "_page_path": lambda p: p, "sweep": lambda: {"moved": [], "back": []}}.items():
            monkeypatch.setattr(store, k, v)
        past(iso(minutes=-2), iso(hours=2))
        assert aw.tick(ar, store, set) == "start"
        run = ar._STATE["run"]
        assert run["engine"] == "claude" and "時間指定" in run["model"] and not (logs / "u.json").exists()
        aw._put({**aw.get(), "to": (datetime.now() + timedelta(seconds=1)).isoformat()})
        time.sleep(1.2)
        assert aw.tick(ar, store, set) == "end"
        for _ in range(80):
            if (logs / "use.jsonl").exists():
                break
            time.sleep(0.1)
        time.sleep(0.3)
        out = capsys.readouterr().out
        assert ar._STATE["proc"].poll() is not None and "作業停止: 時間指定の終わりで停止" in out and not rests and "Error" not in out and "できませんでした" not in out
    finally:
        shutil.rmtree(logs, ignore_errors=True)
