"""OpenCode を「この時刻まで使わない」(2026-12-24)"""
import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import agent_runner as ar, ai_order as ao, ai_window as aw, store  # noqa: E402


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(ao, "FILE", tmp_path / "o.json"); monkeypatch.setattr(ao, "REST", tmp_path / "r.json"); monkeypatch.setattr(ao, "_REST", None)
    monkeypatch.setattr(aw, "FILE", tmp_path / "w.json"); monkeypatch.setattr(ar, "_STATE", {"proc": None, "run": None}); monkeypatch.setattr(ar, "_AUTO", {"said": "", "last_try": 0})
    monkeypatch.setattr(ar, "find_claude", lambda c=None, n=None: "x"); monkeypatch.setattr(ar, "find_command", lambda c=None: "x"); monkeypatch.setattr(ar, "_logged_in", lambda k: True)
    monkeypatch.setattr(ar, "status", lambda lite=False: {"running": False, "last": {}}); monkeypatch.setattr(ar, "_prepare_pages", lambda *a: ["a"]); monkeypatch.setattr(store, "todo_pages", lambda: ["a"])

    def boom(*a, **k):
        raise AssertionError("OpenCode を起動した")
    monkeypatch.setattr(subprocess, "Popen", boom); monkeypatch.setattr(subprocess, "run", boom)


@pytest.mark.parametrize("until", [(datetime.now() + timedelta(hours=9)).isoformat(timespec="minutes"), ""])
def test_never_uses_opencode_while_held(env, until, capsys):
    ao.save(hold={"opencode": until})
    assert ao.load()["mode"]["opencode"] == "auto" and ar.next_ai() is None                # 元の動作は変えない
    assert "使わない" in ar.start("取り込み 1ページ")["message"] and "チェック" in ar.run_now("opencode")["message"]
    assert not ar.check_token()["ok"] and not ar.run_task("t", "x")["started"]
    assert ar.auto_resume() is None and ar.auto_resume() is None and capsys.readouterr().out.count("待ちます") == 1
    ao.save(num={"claude_runs": 5})                                                       # ほかの設定を変えても印は残る
    assert ao.held("opencode")
    aw._put({"key": "claude", "level": "low", "from": (datetime.now() - timedelta(hours=1)).isoformat(), "to": (datetime.now() + timedelta(hours=1)).isoformat()})
    assert ar.next_ai() == "claude"                                                       # 時間を決めた Claude の解析は動く
    ao.save(hold={"opencode": None})
    assert ao.held("opencode") is None
    aw.cancel()
    assert ar.next_ai() == "opencode"


def test_expires_by_itself(env):
    ao.save()
    d = json.loads(ao.FILE.read_text(encoding="utf-8")); d["hold"] = {"opencode": (datetime.now() - timedelta(minutes=1)).isoformat()}
    ao.FILE.write_text(json.dumps(d), encoding="utf-8")
    assert ao.held("opencode") is None and ar.next_ai() == "opencode"
    for bad in ((datetime.now() - timedelta(hours=1)).isoformat(), "あした"):
        with pytest.raises(ValueError):
            ao.save(hold={"opencode": bad})
