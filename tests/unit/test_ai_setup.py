"""解析AIを入れてログインする案内(2026-12-24)"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import agent_runner as ar, ai_order as ao, ai_setup as st  # noqa: E402


def test_every_ai_has_spec_and_https_links():
    assert set(st.SPEC) == set(ao.KEYS)
    for s in st.SPEC.values():
        assert s["links"] and all(u.startswith("https://") for _, u in s["links"])


def test_install_then_login():
    t = st.script("claude", "setup")
    assert t.index("irm https://claude.ai/install.ps1 | iex") < t.index("& $exe auth login")
    assert "Show-Help2" in t and "https://code.claude.com/docs/en/setup" in t
    assert "& $exe login" in st.script("chatgpt", "login", r"C:\x\codex.exe")
    assert "'C:\\a''b\\claude.exe'" in st.script("claude", "login", "C:\\a'b\\claude.exe")


def test_only_known_words_open_window(monkeypatch):
    ran = []
    monkeypatch.setattr(st.subprocess, "Popen", lambda *a, **k: ran.append(a))
    monkeypatch.setattr(st.sys, "platform", "win32")
    assert not ar.open_login("claude & calc")["ok"]
    assert not st.open_window("claude", "x", "c")["ok"] and not st.open_window("claude", "logout", "c")["ok"]
    assert not st.open_window("claude", "login", None)["ok"] and not ran
    assert st.open_window("claude", "setup", None)["ok"] and len(ran) == 1


def test_key_value_is_never_returned(tmp_path):
    f = tmp_path / "auth.json"
    f.write_text(json.dumps({"anthropic": {"type": "api", "key": "SECRET"}}))
    assert st.opencode_services(f) == ["anthropic"]


def test_not_logged_in_does_not_start(tmp_path, monkeypatch):
    monkeypatch.setattr(ao, "FILE", tmp_path / "o.json")
    monkeypatch.setattr(ar, "status", lambda lite=False: {"running": False})
    monkeypatch.setattr(ar, "find_claude", lambda c=None, n=None: "x")
    monkeypatch.setattr(ar, "_logged_in", lambda k: False)
    for k in ("claude", "chatgpt"):
        assert "ログイン" in ar.use_claude("low", "試験", k)["message"]


def test_old_saved_order_gets_chatgpt_last(tmp_path, monkeypatch):
    f = tmp_path / "o.json"
    f.write_text(json.dumps({"order": ["claude", "opencode", "gemini"], "mode": {"claude": "auto"}}))
    monkeypatch.setattr(ao, "FILE", f)
    s = ao.load()
    assert s["order"] == ["claude", "opencode", "gemini", "chatgpt"] and s["mode"]["chatgpt"] == "manual" and s["mode"]["claude"] == "auto"
