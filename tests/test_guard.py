import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from quote import guard as g  # noqa: E402

FAKE = """import sys,json,os,time
from http.server import BaseHTTPRequestHandler,HTTPServer
root,port,life=sys.argv[1],int(sys.argv[2]),float(sys.argv[3])
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        b=json.dumps({"data":root,"pid":os.getpid()}).encode(); self.send_response(200); self.send_header("Content-Length",str(len(b))); self.end_headers(); self.wfile.write(b)
    def log_message(self,*a): pass
open(root+"/starts.txt","a").write(os.environ.get("QUOTE_NO_OPEN","-")+os.environ.get("QUOTE_GUARD_RETRY","-")+"\\n")
if life<0: sys.exit(1)
s=HTTPServer(("127.0.0.1",port),H)
import threading; threading.Timer(life,lambda:os._exit(3)).start()
s.serve_forever()
"""


@pytest.fixture
def env(tmp_path, monkeypatch):
    if sys.platform == "win32":
        pytest.skip("Linux 用の試し")
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    (tmp_path / "fake.py").write_text(FAKE, encoding="utf-8")
    monkeypatch.setattr(g, "BEAT_SEC", 0.3)
    monkeypatch.setattr(g, "UP_SEC", 5)
    monkeypatch.setattr(g.Guard, "alert", lambda self, fails: (tmp_path / "alert.json").write_text(json.dumps(fails)) and None)
    real = time.sleep
    monkeypatch.setattr(g.time, "sleep", lambda s: real(min(s, 0.2)))
    procs = []

    def app(life):
        p = subprocess.Popen([sys.executable, str(tmp_path / "fake.py"), str(tmp_path), str(port), str(life)])
        procs.append(p)
        threading.Thread(target=p.wait, daemon=True).start()
        return p

    def bat(life):
        (tmp_path / "見積アプリ常駐.bat").write_text(f'exec "{sys.executable}" "{tmp_path}/fake.py" "{tmp_path}" {port} {life}\n', encoding="utf-8")
    yield tmp_path, port, app, bat
    subprocess.run(["pkill", "-f", str(tmp_path / "fake.py")])


def _guard(env, p):
    d, port, _, _ = env
    return g.Guard(p.pid, port, str(d), str(d / "state"))


def test_crash_is_restarted(env):
    d, _, app, bat = env
    bat(30)
    p = app(1.0)
    assert _guard(env, p).run() == "relaunched"
    assert (d / "starts.txt").read_text().splitlines()[-1] == "11"             # 画面は開かない・起動し直しの印
    assert list((d / "logs").glob("crash_*.txt")) and len(g._load(d / "state")["fails"]) == 1


def test_quit_is_left_alone(env):
    d, _, app, bat = env
    bat(30)
    p = app(1.0)
    g._save(d / "state", expect={"pid": p.pid, "kind": "quit"})
    assert _guard(env, p).run() == "quit"
    assert len((d / "starts.txt").read_text().splitlines()) == 1


def test_gives_up_after_five(env, monkeypatch):
    d, _, app, bat = env
    monkeypatch.setattr(g, "UP_SEC", 1)
    bat(-1)                                                                     # 起動してもすぐ止まる
    p = app(0.5)
    assert _guard(env, p).run() == "gave up"
    assert len((d / "starts.txt").read_text().splitlines()) == 1 + 5 and len(json.loads((d / "alert.json").read_text())) == 6


def test_update_that_does_not_start(env, monkeypatch):
    d, _, app, bat = env
    monkeypatch.setattr(g, "UP_SEC", 1)
    bat(30)
    p = app(0.5)
    g._save(d / "state", expect={"pid": p.pid, "kind": "restart"})
    monkeypatch.setattr(g, "UP_SEC", 3)
    assert _guard(env, p).run() == "relaunched"                                 # 更新の後に立ち上がらない → 見張り役が起動する


def test_hang(env, monkeypatch):
    d, _, app, bat = env
    monkeypatch.setattr(g, "HANG_MISS", 3)
    monkeypatch.setattr(g, "ping", lambda *a, _r=g.ping, **k: _r(*a, timeout=0.3))
    bat(30)
    p = app(60)
    time.sleep(1)
    os.kill(p.pid, signal.SIGSTOP)
    assert _guard(env, p).run() == "relaunched"
    assert "固まって" in g._load(d / "state")["fails"][0]["why"]


def test_runs_alone():
    """見張り役は標準の部品だけで動く(アプリが壊れていても動くように)"""
    r = subprocess.run([sys.executable, "-I", g.__file__, "x"], capture_output=True, text=True)
    assert "ValueError" in r.stderr or "IndexError" in r.stderr
    assert "ImportError" not in r.stderr
