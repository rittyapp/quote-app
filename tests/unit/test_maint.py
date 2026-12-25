"""ほかの PC から常駐モニターを開く(2026-12-23)"""
import base64
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import access_control as ac, maint  # noqa: E402

KEY = "Hoshu-Kagi-2026"


@pytest.fixture()
def tok(tmp_path, monkeypatch):
    monkeypatch.setattr(ac, "FILE", tmp_path / "access_control.json")
    monkeypatch.setattr(ac, "_data", None)
    monkeypatch.setattr(ac, "ITER", 1000)
    monkeypatch.setattr(maint.time, "sleep", lambda s: None)
    for x in (maint._ip_fail, maint._ip_lock, maint._all_fail, maint._nonces):
        x.clear()
    maint._all_lock[0] = 0.0
    t = ac.new_token()
    ac.seen(t, "10.0.0.5", "pc5", True)
    ac.set_device(ac.dev_id(t), True, "srv")
    return t


def test_open_until_key_is_set(tok):
    assert maint.may_open(tok, "10.0.0.5")
    assert not maint.may_open(ac.new_token(), "10.0.0.6") and not maint.may_open(None, "10.0.0.6")   # つなぐ許可が無い PC
    for bad in ("short", "123456789012", "aaaaaaaaaaaaaaa"):
        assert not maint.set_key(bad, bad, "srv")["ok"]
    assert maint.set_key(KEY, KEY, "srv")["ok"]
    assert KEY not in ac.FILE.read_text(encoding="utf-8") and "hash" not in maint.state()
    assert not maint.may_open(tok, "10.0.0.5")
    assert not maint.unlock(tok, "10.0.0.5", "chigau", "pc5")["ok"]
    assert "chigau" not in ac.FILE.read_text(encoding="utf-8")
    assert maint.unlock(tok, "10.0.0.5", KEY, "pc5")["ok"]
    assert maint.may_open(tok, "10.0.0.5") and not maint.may_open(tok, "10.0.0.9")                   # 印だけ盗んでも別の PC では開けない
    maint.leave(tok, "pc5"); assert not maint.may_open(tok, "10.0.0.5")
    maint.unlock(tok, "10.0.0.5", KEY, "pc5")
    ac._load()["maint"]["sessions"][ac.dev_id(tok)]["at"] = "2020-01-01T00:00:00"
    assert maint.may_open(tok, "10.0.0.5")                                                           # 標準は時間の制限なし
    assert maint.set_limit(True, "srv")["ok"] and maint.state()["limit"] and not maint.may_open(tok, "10.0.0.5")
    maint.set_limit(False, "srv"); assert not maint.may_open(tok, "10.0.0.5")                        # 切れた印は生き返らない
    maint.unlock(tok, "10.0.0.5", KEY, "pc5"); maint.set_limit(True, "srv"); assert maint.may_open(tok, "10.0.0.5")
    ac._load()["maint"]["sessions"][ac.dev_id(tok)] = {"ip": "10.0.0.5", "until": "2020-01-01T00:00:00"}   # 前の版の印
    maint.set_limit(False, "srv"); assert not maint.may_open(tok, "10.0.0.5")
    maint.set_limit(True, "srv"); maint.set_key(KEY + "x", KEY + "x", "srv"); assert maint.state()["limit"]
    maint.clear_key("srv"); assert maint.may_open(tok, "10.0.0.5")


def test_lock_and_revoked(tok):
    maint.set_key(KEY, KEY, "srv")
    for _ in range(9):
        maint.unlock(tok, "10.0.0.5", "nope", "pc5")
    assert "locked" not in maint.unlock(tok, "10.0.0.7", "nope", "pc5")
    for _ in range(1):
        maint.unlock(tok, "10.0.0.5", "nope", "pc5")
    assert maint.unlock(tok, "10.0.0.5", KEY, "pc5").get("locked") <= 60
    maint._ip_lock.clear(); maint.unlock(tok, "10.0.0.5", KEY, "pc5")
    ac.set_device(ac.dev_id(tok), False, "srv")
    assert not maint.may_open(tok, "10.0.0.5")


def test_sealed_once_only(tok):
    pub = pytest.importorskip("nacl.public")
    b64 = lambda b: base64.b64encode(b).decode()

    def seal(path="/x"):
        o, k = maint.offer(tok), pub.PrivateKey.generate()
        n = b"1" * 24
        c = pub.Box(k, pub.PublicKey(base64.b64decode(o["pk"]))).encrypt(json.dumps({"n": o["n"], "path": path, "body": {"p": "ひみつ"}}).encode(), n).ciphertext
        return {"sealed": {"pk": b64(bytes(k.public_key)), "nonce": b64(n), "box": b64(c)}}
    s = seal()
    assert maint.unseal(tok, "/x", s) == {"p": "ひみつ"}
    for t, p, b in ((tok, "/x", s), (tok, "/y", seal()), ("other", "/x", seal()), (tok, "/x", {"p": "平文"})):   # 使い回し・宛先違い・別の端末・平文
        with pytest.raises(ValueError):
            maint.unseal(t, p, b)


def test_bare_server_only_monitor(tok):
    assert maint.bare()
    for p in ("/monitor", "/accounts", "/progress", "/nacl.js", "/api/server/status", "/api/auth/admin", "/api/maint/offer", "/api/hakudo/account"):
        assert maint.monitor_path(p), p
    for p in ("/", "/index.html", "/buyq", "/api/records", "/api/record", "/api/facts", "/work/a.png", "/done/a.png", "/api/upload", "/api/hakudo/products", "/monitor/../"):
        assert not maint.monitor_path(p), p
    maint.set_key(KEY, KEY, "srv"); assert not maint.bare()
    maint.clear_key("srv"); ac.set_password("Mitsu-2026!", "Mitsu-2026!", "srv"); assert not maint.bare()


def test_is_server(monkeypatch):
    import http.server
    import threading
    from quote import netcheck as nc

    class A(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            b = b'{"app":"auto-quote"}'
            self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

        def log_message(self, *a):
            pass
    s = http.server.HTTPServer(("127.0.0.1", 0), A)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    monkeypatch.setattr(nc, "_CACHE", {"at": 0.0, "val": []})
    nc._PEER.clear()
    monkeypatch.setattr(nc, "PORTS", f"{s.server_port}-{s.server_port}")
    assert nc.is_server("127.0.0.1")
    s.shutdown(); s.server_close(); nc._PEER.clear()
    assert not nc.is_server("127.0.0.1")
