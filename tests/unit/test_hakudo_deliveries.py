"""白銅のお届け先: 未ログインで 500 になっていた(2026-12-23)"""
import sys
import urllib.error
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import hakudo_web as hw  # noqa: E402


@pytest.fixture(autouse=True)
def no_cache(monkeypatch):
    monkeypatch.setattr(hw, "_cache_get", lambda *a: None)
    monkeypatch.setattr(hw, "_cache_put", lambda *a: None)


def _500(*a, **k):
    raise urllib.error.HTTPError("https://example.invalid", 500, "Internal Server Error", {}, None)


def test_guest_does_not_ask(monkeypatch):
    monkeypatch.setattr(hw, "_session", lambda cfg: (None, False, "未登録"))
    monkeypatch.setattr(hw, "_jpost", _500)
    assert hw.deliveries({})["logged_in"] is False


def test_logged_in_500_is_one_line(monkeypatch):
    monkeypatch.setattr(hw, "_session", lambda cfg: (None, True, None))
    monkeypatch.setattr(hw, "_jpost", _500)
    with pytest.raises(OSError) as e:
        hw.deliveries({})
    m = hw.net_message(e.value)
    assert "500" in m and "\n" not in m


def test_logged_in_ok(monkeypatch):
    monkeypatch.setattr(hw, "_session", lambda cfg: (None, True, None))
    monkeypatch.setattr(hw, "_jpost", lambda *a: {"Details": [{"RiyoNonyusCd": "001", "Nonyusm": "見本"}]})
    r = hw.deliveries({})
    assert r["logged_in"] and r["default"] == "001"
