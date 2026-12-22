"""server.json(動いている見積アプリの場所と状態)の記録と、生きているサーバーの判定。"""
from datetime import datetime, timedelta

from quote import server_info as si


def test_write_and_alive(tmp_path):
    p = tmp_path / "server.json"
    si._write({"PC-A": si.entry(8765, True, "2026-10-22T10:00:00")}, p)
    old = si.entry(8766, True, "2026-10-22T09:00:00")
    old["heartbeat_at"] = (datetime.now() - timedelta(hours=1)).isoformat(timespec="seconds")
    si._write({"PC-B": old}, p)
    stopped = si.entry(8767, True, "2026-10-22T09:00:00", status="stopped")
    si._write({"PC-C": stopped}, p)
    d = si.read(p)
    assert set(d["servers"]) == {"PC-A", "PC-B", "PC-C"}
    a = si.alive(path=p)
    assert [s["port"] for s in a] == [8765]                 # 古い・止まったサーバーは除く
    assert any(u.endswith(":8765") for u in a[0]["urls"])


def test_local_only_has_no_lan_urls():
    e = si.entry(8765, False, "x")
    assert e["urls"] == ["http://localhost:8765"] and e["ips"] == []


def test_read_missing(tmp_path):
    assert si.read(tmp_path / "none.json") == {"servers": {}}
