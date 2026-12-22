"""NAS に先に入れた新しいファイルがあっても、GitHub の版と同じ中身なら自動で更新できる。違う中身なら止めて知らせる(2026-12-22)"""
import subprocess

from quote import updater as u


def _g(d, *a):
    r = subprocess.run(["git", "-C", str(d), "-c", "user.name=t", "-c", "user.email=t@t", *a], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def _setup(tmp_path, monkeypatch):
    up, me = tmp_path / "up", tmp_path / "me"
    up.mkdir(); _g(up, "init", "-q", "-b", "main"); (up / "a.py").write_text("1\n"); _g(up, "add", "-A"); _g(up, "commit", "-qm", "1")
    _g(tmp_path, "clone", "-q", str(up), str(me))
    (up / "a.py").write_text("2\n"); (up / "新しい.py").write_text("new\n"); _g(up, "add", "-A"); _g(up, "commit", "-qm", "2")
    _g(me, "fetch", "-q")
    monkeypatch.setattr(u, "DATA", me); monkeypatch.setitem(u._S, "applying", False)
    monkeypatch.setattr(u, "restart", lambda: None)
    (me / "a.py").write_text("2\n")                    # 先に入れた(GitHub と同じ)
    return me


def test_same_content(tmp_path, monkeypatch):
    me = _setup(tmp_path, monkeypatch); (me / "新しい.py").write_text("new\n")
    r = u.apply()
    assert r["ok"], r
    assert (me / "新しい.py").read_text() == "new\n" and _g(me, "status", "--porcelain") == ""


def test_different_content(tmp_path, monkeypatch):
    me = _setup(tmp_path, monkeypatch); (me / "新しい.py").write_text("ちがう\n", encoding="utf-8")
    r = u.apply()
    assert not r["ok"] and "新しい.py" in r["message"] and (me / "新しい.py").read_text(encoding="utf-8") == "ちがう\n"
    assert not u._S["applying"]


def test_pull_fails_restores(tmp_path, monkeypatch):
    """更新の途中で通信が切れても、先に入れてあったファイルは元のまま残る"""
    me = _setup(tmp_path, monkeypatch); (me / "新しい.py").write_text("new\n")
    (tmp_path / "up").rename(tmp_path / "gone")
    r = u.apply()
    assert not r["ok"] and (me / "新しい.py").read_text() == "new\n" and (me / "a.py").read_text() == "2\n"


def test_history_rewritten(tmp_path, monkeypatch):
    """配布元の履歴を作り直しても更新できる。このPCの設定・データは残る(2026-12-22)"""
    up, me = tmp_path / "up", tmp_path / "me"
    up.mkdir(); (up / "config").mkdir(); _g(up, "init", "-q", "-b", "main")
    (up / "a.py").write_text("1\n"); (up / "config" / "x.yaml").write_text("k: 1\nm: 1\n"); (up / ".gitignore").write_text("/db/\n")
    _g(up, "add", "-A"); _g(up, "commit", "-qm", "1"); _g(up, "commit", "-qm", "2", "--allow-empty")
    _g(tmp_path, "clone", "-q", str(up), str(me))
    (me / "config" / "x.yaml").write_text("k: 9\nm: 1\n"); (me / "db").mkdir(); (me / "db" / "d.json").write_text("{}")
    _g(up, "checkout", "-q", "--orphan", "new"); (up / "a.py").write_text("3\n"); (up / "b.py").write_text("b\n")
    _g(up, "add", "-A"); _g(up, "commit", "-qm", "new"); _g(up, "branch", "-M", "main")
    monkeypatch.setattr(u, "DATA", me); monkeypatch.setitem(u._S, "applying", False); monkeypatch.setattr(u, "restart", lambda: None)
    s = u.check()
    assert s["behind"] == 1 and s["ahead"] == 0 and not s["error"]
    r = u.apply()
    assert r["ok"], r
    assert (me / "a.py").read_text() == "3\n" and (me / "b.py").exists() and (me / "db" / "d.json").exists()
    assert (me / "config" / "x.yaml").read_text() == "k: 9\nm: 1\n" and _g(me, "rev-parse", "HEAD") == _g(up, "rev-parse", "main")
    assert u.check()["behind"] == 0
    (up / "a.py").write_text("4\n"); _g(up, "commit", "-qam", "next")                      # その次からは普通の更新
    monkeypatch.setitem(u._S, "applying", False)
    assert u.check()["behind"] == 1 and u.apply()["ok"] and (me / "a.py").read_text() == "4\n"
    _g(me, "checkout", "-q", "--", "."); _g(me, "commit", "-qm", "dev", "--allow-empty")
    assert not u.rewritten()                                                               # 手元で進んでいるだけの開発PCは違う
