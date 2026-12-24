"""解析AIの使った量の記録と、使い過ぎの見張り(2026-12-24)"""
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import agent_runner as ar, ai_usage as us  # noqa: E402


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(us, "FILE", tmp_path / "u.jsonl")
    monkeypatch.setattr(us, "DATA", tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(us, "_PRE", {"ok": None, "at": 0.0, "why": ""})


def _db(home, cwd, n=2, at=None):
    d = home / ".local" / "share" / "opencode"
    d.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(d / "opencode.db")
    c.execute("create table if not exists session (id text, directory text, time_created integer)")
    c.execute("create table if not exists message (id text, session_id text, data text)")
    s = f"s{time.time_ns()}"
    c.execute("insert into session values (?,?,?)", (s, cwd, int((at or time.time()) * 1000)))
    for i in range(n):
        c.execute("insert into message values (?,?,?)", (f"{s}{i}", s, json.dumps({"role": "assistant", "tokens": {"input": 1000, "output": 200, "reasoning": 50, "cache": {"read": 5000, "write": 0}}})))
    c.execute("insert into message values ('u',?,?)", (s, json.dumps({"role": "user"})))
    c.commit()
    c.close()


def test_opencode_tokens_only_of_this_folder_and_time(tmp_path):
    t = time.time()
    _db(tmp_path, "C:\\見積\\")
    _db(tmp_path, "C:/ほか")
    _db(tmp_path, "C:/見積", at=t - 9999)
    u = us.tokens("opencode", "c:/見積", t)
    assert (u["new"], u["cache_read"], u["calls"]) == (2500, 10000, 2)
    assert us.tokens("opencode", "C:/無い", t) is None


def test_claude_tokens_count_one_reply_once(tmp_path):
    d = tmp_path / ".claude" / "projects" / "x"
    d.mkdir(parents=True)
    ln = {"type": "assistant", "cwd": "/w", "timestamp": datetime.utcnow().isoformat() + "Z", "message": {"id": "m1", "usage": {"input_tokens": 3, "output_tokens": 10, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 20}}}
    (d / "a.jsonl").write_text((json.dumps(ln) + "\n") * 3)
    assert us.tokens("claude", "/w", time.time() - 5)["new"] == 33


def _run(**k):
    n = datetime.now()
    return {"started_at": (n - timedelta(minutes=k.pop("m", 2))).isoformat(timespec="seconds"), "ended_at": n.isoformat(timespec="seconds"), "engine": "opencode", "pages": ["A_p001"], "reason": "自動", "returncode": 0, **k}


def test_waste_is_named_and_stopped(tmp_path):
    (tmp_path / "bad.log").write_text("$ python --version\n$ where python\n$ Get-Command python | fl\n$ py --version\n$ python -V\n", encoding="utf-8")
    (tmp_path / "ok.log").write_text('$ python "【6】DATA/run.py" codes\n→ Read a.png\n← Write x_facts.json\n$ python 【6】DATA/run.py put A_p001 x --done\n', encoding="utf-8")
    assert "Python" in us.runaway(_run(log="bad.log"), "/w") and us.runaway(_run(log="ok.log"), "/w") is None
    r = us.record(_run(log="ok.log"), ["A_p001"], "/w")
    assert not r["warn"] and r["ops"] == 4 and r["count"]["images"] == 1
    assert "1枚に 12分" in " ".join(us.record(_run(log="ok.log", m=12), ["A_p001"], "/w")["warn"])


def test_far_above_usual_is_stopped(tmp_path):
    for _ in range(us.BASE_N):
        us.add({**us.make(_run(), ["A_p001"], "/w"), "per_page": {"new": 1000}})
    t = time.time()
    _db(tmp_path, "/w", n=2, at=t)
    assert us.runaway(_run(), "/w") is None                       # 2.5倍は止めない
    _db(tmp_path, "/w", n=6, at=t)
    assert "ふだんの" in us.runaway(_run(), "/w")


def test_page_without_result_is_held_but_quota_is_not_counted():
    for _ in range(2):
        us.record(_run(), [], "/w")
    us.record(_run(quota_text="limit"), [], "/w")
    assert us.held() == set()
    us.record(_run(), [], "/w")
    assert us.held() == {"A_p001"} and us.by_hand("今すぐ解析(OpenCode)") and us.by_hand("Claude(Sonnet)で解析(常駐モニター)") and not us.by_hand("自動(TODOが残っている 1ページ)")
    us.record(_run(), ["A_p001"], "/w")
    assert us.held() == set()


@pytest.mark.skipif(sys.platform == "win32", reason="sh を使う")
def test_preflight_uses_the_ai_environment(tmp_path, monkeypatch):
    root = Path(ar.__file__).resolve().parents[2]
    monkeypatch.setattr(us, "DATA", root)
    env = {**ar.ai_env(), "PYTHONUTF8": "1"}
    assert "run.py" in us.preflight(str(tmp_path), env)            # 場所が違う = 動かない → 始めない
    us._PRE["ok"] = None
    assert us.preflight(str(root.parent), env) is None


def test_backfill_once(tmp_path):
    f = tmp_path / "runs.jsonl"
    f.write_text(json.dumps({**_run(), "event": "end"}) + "\n")
    assert us.backfill(f, "/w", {}) == 1 and us.backfill(f, "/w", {}) == 0
    assert us.days()[datetime.now().strftime("%Y-%m-%d")]["unknown"] == 1


def _clock(monkeypatch, left, wrote=0.0, **k):
    c = us.Clock(_run(pages=["A_p001", "B_p001"], **k), now=1000.0)
    monkeypatch.setattr(c, "_open", lambda: (list(left), wrote))
    return c


def test_slow_page_is_told_then_stopped(monkeypatch):
    left = ["A_p001", "B_p001"]
    c = _clock(monkeypatch, left)
    assert c.tick(0, 1000 + 4 * 60) == (None, None)
    left.remove("A_p001")                                          # 1枚終わったら、次の1枚は0分から数え直す
    assert c.tick(0, 1000 + 4.5 * 60) == (None, None) and c.times == {"A_p001": 4.5}
    assert c.tick(0, 1000 + 9 * 60) == (None, None)
    say, stop = c.tick(0, 1000 + 10 * 60)
    assert "5分を超えています" in say and "操作を続けている" in say and stop is None
    assert c.tick(0, 1000 + 11 * 60) == (None, None)               # 知らせるのは1回だけ
    assert "停止" in c.tick(0, 1000 + 14.6 * 60)[1]


def test_waiting_for_the_ai_is_called_lag_and_writing_gets_more_time(monkeypatch):
    c = _clock(monkeypatch, ["A_p001"])
    out = [c.tick(60, 1000 + i * 30) for i in range(1, 22)]
    assert "返事待ち" in next(s for s, _ in out if s) and "返事待ち" in out[-1][1]
    c = _clock(monkeypatch, ["A_p001", "B_p001"], wrote=1000 + 10 * 60)
    assert c.tick(0, 1000 + 10.5 * 60)[1] is None and c.tick(0, 1000 + 15.5 * 60)[1]


def test_limits_are_learned_from_results():
    assert us.limits("opencode", "m")["stop"] == us.STOP_MIN
    for i in range(20):
        us.add({**us.make(_run(model="m"), ["A_p001"], "/w"), "page_times": {"A_p001": 4.0 if i > 16 else 1.0}, "levels": {"A_p001": "難しい" if i > 16 else "簡単"}})
    li = us.limits("opencode", "m(今日 2回目)")
    assert li == {"warn": 6.0, "stop": 12.0, "n": 20, "learned": True}
    s = us.speed()[0]
    assert (s["mid"], s["levels"]["難しい"]["mid"], s["lim_stop"]) == (1.0, 4.0, 12.0)


def test_level():
    assert us.level({"features": {"holes": [{}]}}) == "簡単" and us.level({"features": {"holes": [{}] * 4}}) == "ふつう" and us.level({"materials": [1, 2]}) == "難しい"


def test_level_when_ai_writes_a_number():
    """AIが「穴 3」のように数で書いた図面でも、記録が落ちない(2026-12-24)"""
    assert us.level({"features": {"holes": [{}], "geometric_tolerances": 3}}) == "ふつう" and us.level({"features": {"holes": 8, "geometric_tolerances": None}, "materials": None}) == "難しい"
    assert us.level({"features": {"holes": "なし", "geometric_tolerances": {"a": 1}}}) == "簡単"


def test_missing_records_are_filled_later(tmp_path):
    now = datetime.now()
    f = tmp_path / "runs.jsonl"
    t = lambda h: (now - timedelta(hours=h)).isoformat(timespec="seconds")   # noqa: E731
    f.write_text("".join(json.dumps({"event": "end", "started_at": t(h), "ended_at": t(h - .1), "engine": "claude", "pages": ["A"]}) + "\n" for h in (200, 5, 2)), encoding="utf-8")
    us.add({"kind": "run", "started_at": t(300), "old": 2}); us.add({"kind": "run", "started_at": t(5)})
    assert us.backfill(f, "/w", {}) == 1 and us.backfill(f, "/w", {}) == 0        # 抜けていた2時間前の物だけ
