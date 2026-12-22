"""接続の許可(2026-12-21)"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import access_control as ac  # noqa: E402


@pytest.fixture()
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(ac, "FILE", tmp_path / "access_control.json")
    monkeypatch.setattr(ac, "_data", None)
    monkeypatch.setattr(ac, "ITER", 1000)
    monkeypatch.setattr(ac.time, "sleep", lambda s: None)
    ac._ip_fail.clear(); ac._ip_lock.clear(); ac._all_fail.clear(); ac._all_lock[0] = 0.0; ac._last_wrong.clear()
    return tmp_path / "access_control.json"


def test_password_rules_and_no_plaintext(fresh):
    assert not ac.set_password("abcdefgh", "abcdefgX", "srv")["ok"]          # 2回が違う
    assert not ac.set_password("abc", "abc", "srv")["ok"]                    # 短い
    assert not ac.set_password("aaaaaaaa", "aaaaaaaa", "srv")["ok"]          # 同じ文字
    assert ac.set_password("Mitsu-2026!", "Mitsu-2026!", "srv")["ok"]
    raw = fresh.read_text(encoding="utf-8")
    assert "Mitsu-2026" not in raw
    st = ac.admin()["password"]
    assert st["set"] and st["changed_by"] == "srv" and "hash" not in json.dumps(ac.admin())


def test_login_wrong_then_right(fresh):
    ac.set_password("Mitsu-2026!", "Mitsu-2026!", "srv")
    tok = ac.new_token()
    assert not ac.is_allowed(tok)
    r = ac.login(tok, "10.0.0.5", "pc5", "wrong-pass", "pc5(10.0.0.5)")
    assert not r["ok"]
    d = [x for x in ac.admin()["devices"] if x["ip"] == "10.0.0.5"][0]
    assert d["tries"] == 1 and d["last_wrong"] == "wrong-pass" and not d["allowed"]
    assert "wrong-pass" not in fresh.read_text(encoding="utf-8")          # 間違えた文字はファイルに残さない
    assert ac.login(tok, "10.0.0.5", "pc5", "Mitsu-2026!", "pc5")["ok"]
    assert ac.is_allowed(tok)
    assert ac.allowed_ip("10.0.0.5") and not ac.allowed_ip("10.0.0.6")


def test_lock_after_5(fresh):
    ac.set_password("Mitsu-2026!", "Mitsu-2026!", "srv")
    tok = ac.new_token()
    for _ in range(5):
        ac.login(tok, "10.0.0.7", "pc7", "nope-nope", "pc7")
    r = ac.login(tok, "10.0.0.7", "pc7", "Mitsu-2026!", "pc7")             # 止まっている間は正しくても通さない
    assert not r["ok"] and r.get("locked")
    assert not ac.is_allowed(tok)


def test_server_check_and_ip(fresh):
    tok = ac.new_token()
    ac.seen(tok, "10.0.0.9", "pc9", True)
    d = ac.admin()["devices"][0]
    assert ac.set_device(d["id"], True, "srv")["ok"] and ac.is_allowed(tok)
    assert ac.set_ip("10.0.0.9", False, "srv")["ok"] and not ac.is_allowed(tok)
    assert ac.set_ip("10.0.0.20", True, "srv").get("pending")              # まだ来ていない IP は次に来た PC を許可
    t2 = ac.new_token()
    ac.seen(t2, "10.0.0.20", "pc20", True)
    assert ac.is_allowed(t2)
    hist = [h["what"] for h in ac.admin()["history"]]
    assert any("取り消し" in w for w in hist)


def test_no_password_cannot_login(fresh):
    assert not ac.login(ac.new_token(), "10.0.0.3", "pc3", "x" * 9, "pc3")["ok"]


def test_closed_by_default(fresh):
    """初期設定: パスワードを決めるまで、ほかの PC はつなげない(2026-12-22)"""
    assert not ac.is_open() and not ac.admin()["open_no_password"]


def test_open_when_no_password(fresh):
    tok = ac.new_token()
    ac.set_open(True, "srv")
    assert ac.is_open()
    assert ac.auto_allow(tok, "10.0.0.30", "pc30") and ac.is_allowed(tok)
    ac.set_password("Mitsu-2026!", "Mitsu-2026!", "srv")
    assert not ac.is_open() and ac.is_allowed(tok)                       # 未設定の間につないだ PC は設定後もそのまま
    d = [x for x in ac.admin()["devices"] if x["ip"] == "10.0.0.30"][0]
    ac.set_device(d["id"], False, "srv")
    ac.clear_password("srv")
    assert not ac.auto_allow(tok, "10.0.0.30", "pc30")                   # 取り消した PC は自動で戻さない


def test_migrate_from_history(fresh, monkeypatch):
    from quote import access_log
    monkeypatch.setattr(access_log, "known", lambda: [{"ip": "192.168.11.22", "pc": "PC-A"}, {"ip": "127.0.0.1", "pc": "sekkei2(このPC)"},
                                                      {"ip": "192.168.11.24", "pc": "PC-B"}])
    assert ac.migrate_from_history(["192.168.11.10"]) == 2
    assert ac.migrate_from_history() == 0                                 # 2回目はしない
    ac.set_password("Mitsu-2026!", "Mitsu-2026!", "srv")
    t = ac.new_token()
    ac.seen(t, "192.168.11.22", "PC-A", False)                        # 画面でなく API から来ても通す
    assert ac.is_allowed(t)
