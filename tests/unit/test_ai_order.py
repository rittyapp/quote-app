"""解析AIの優先順位と動作(2026-12-22)"""
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import agent_runner as ar, ai_order as ao  # noqa: E402


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(ao, "FILE", tmp_path / "o.json")
    monkeypatch.setattr(ao, "REST", tmp_path / "r.json")
    monkeypatch.setattr(ao, "_REST", None)


def test_default_is_as_before():
    s = ao.load()
    assert s["order"][0] == "opencode" and s["mode"] == {"opencode": "auto", "claude": "manual", "gemini": "manual", "chatgpt": "manual"} and s["preread"]
    ao.rest("opencode", time.time() + 600, "x")
    assert ao.pick(lambda k: True) is None                         # Claude・Gemini は、決めるまで自動では使わない


def test_order_falls_to_next_and_comes_back(monkeypatch):
    ao.save(["opencode", "gemini", "claude", "chatgpt"], {"claude": "auto", "gemini": "auto"})
    up = {"opencode", "claude", "gemini"}
    assert ao.pick(up.__contains__) == "opencode"
    ao.rest("opencode", time.time() + 600, "トークン切れ")
    assert ao.pick(up.__contains__) == "gemini"
    assert ao.pick({"claude"}.__contains__) == "claude"
    ao._REST = None                                               # アプリを起動し直しても休みは残る
    assert ao.pick(up.__contains__) == "gemini"
    ao.wake("opencode")
    assert ao.pick(up.__contains__) == "opencode"
    ao.save(mode={"opencode": "off"})
    assert ao.pick(up.__contains__) == "gemini"
    with pytest.raises(ValueError):
        ao.save(order=["opencode"])


def test_stopped_opencode_hands_over(monkeypatch):
    """OpenCode がトークン切れ → 「自動」の次のAIが続きを始める。初期設定では始めない"""
    from quote import store
    calls = []
    monkeypatch.setattr(ar, "_ready", lambda k, c: True)
    monkeypatch.setattr(ar, "status", lambda lite=False: {"running": False})
    monkeypatch.setattr(ar, "start", lambda r, p=None: calls.append((r, p)) or {"started": True})
    monkeypatch.setattr(store, "todo_pages", lambda: ["A_p001"])
    monkeypatch.setattr(ar, "_STATE", {"proc": None, "run": None})
    ar._rest_opencode("quota")
    ar.ask_claude("トークン切れです")
    assert calls == []
    ao.save(mode={"gemini": "auto"})
    ar.ask_claude("トークン切れです")
    assert calls and calls[0][1] == ["A_p001"] and ar.next_ai() == "gemini"


def test_off_refuses_button(monkeypatch):
    monkeypatch.setattr(ar, "status", lambda lite=False: {"running": False})
    ao.save(mode={"claude": "off"})
    r = ar.use_claude("low", "テスト", "claude")
    assert not r["ok"] and "使わない" in r["message"]


def test_today_only_auto_ends_at_midnight(monkeypatch):
    ao.save(today={"gemini": True})
    ao.rest("opencode", time.time() + 600)
    assert ao.load()["mode"]["gemini"] == "manual" and ao.pick(lambda k: True) == "gemini"
    monkeypatch.setattr(ao, "_today", lambda: "2099-01-01")          # 次の日
    assert ao.pick(lambda k: True) is None and ao.load()["today"] == {}


def test_numbers_override_config_and_are_checked():
    ao.save(num={"gemini_runs": "8", "batch_pages": 5, "budget_usd": "2.5"})
    c = ao.overlay({"gemini": {"daily_runs": 3, "model": "x"}, "batch_pages": 3, "probe_min": 60})
    assert c == {"gemini": {"daily_runs": 8, "model": "x", "budget_usd": 2.5}, "batch_pages": 5, "probe_min": 60}
    for bad in ({"gemini_runs": -1}, {"batch_pages": 0}, {"claude_runs": 1.5}, {"probe_min": "あ"}, {"x": 1}):
        with pytest.raises(ValueError):
            ao.save(num=bad)
    assert ao.load()["num"]["batch_pages"] == 5


def test_run_now_checks_limit(monkeypatch):
    from quote import store
    monkeypatch.setattr(ar, "status", lambda lite=False: {"running": False})
    monkeypatch.setattr(ar, "find_claude", lambda c=None, n=None: "x")
    monkeypatch.setattr(ar, "alt_used_today", lambda k: 3)
    monkeypatch.setattr(store, "todo_pages", lambda: [])
    ao.save(num={"gemini_runs": 3})
    assert "上限" in ar.run_now("gemini")["message"]
    ao.save(num={"gemini_runs": 4})
    assert "読み取り待ち" in ar.run_now("gemini")["message"]
