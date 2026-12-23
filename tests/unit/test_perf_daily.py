"""速さの測定は1日1回・だれも使っていない時だけ(2026-12-23 ユーザー指示)"""
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import perf  # noqa: E402


class Stop(BaseException):
    pass


def _run(monkeypatch, turns, idle):
    n = [0]

    def sleep(_):
        n[0] += 1
        if n[0] > turns:
            raise Stop
    monkeypatch.setattr(perf.time, "sleep", sleep)
    with pytest.raises(Stop):
        perf.daily_loop(idle)


def test_once_a_day_even_after_restart(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(perf, "_speed_file", lambda: tmp_path / "s.json")
    monkeypatch.setattr(perf, "WORK", tmp_path / "w"); monkeypatch.setattr(perf, "DONE", tmp_path / "d"); monkeypatch.setattr(perf, "DATA", tmp_path)
    perf.SPEED.clear()
    _run(monkeypatch, 5, lambda: False)
    assert "速さの確認" not in capsys.readouterr().out          # 使っている間は測らない
    _run(monkeypatch, 5, lambda: True)
    assert capsys.readouterr().out.count("速さの確認") == 1
    perf.SPEED.clear()                                          # 起動し直し
    _run(monkeypatch, 5, lambda: True)
    assert "速さの確認" not in capsys.readouterr().out
    perf.SPEED["at"] = (datetime.now() - timedelta(days=1)).isoformat(); perf._save_speed()
    _run(monkeypatch, 5, lambda: True)
    assert capsys.readouterr().out.count("速さの確認") == 1


def test_client_once_per_pc_and_slow_is_silent(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(perf, "REPORTS", tmp_path / "r.jsonl")
    assert not perf.client_done("10.0.0.5")
    perf.report("10.0.0.5", "pc5", {"ping_ms": 1})
    assert perf.client_done("10.0.0.5") and not perf.client_done("10.0.0.6")
    perf.note("GET", "/api/x", 9.0)
    assert capsys.readouterr().out == ""
