"""LAN の見積サーバーの一覧(見出しの「接続先」。2026-12-22)"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import netcheck, server_info  # noqa: E402


def test_discover_adds_shared_record(monkeypatch):
    monkeypatch.setattr(netcheck, "_broadcasts", lambda: [])
    monkeypatch.setattr(netcheck, "_INFO", {"host": "PC-A"})
    monkeypatch.setattr(server_info, "alive", lambda: [
        {"host": h, "ips": [ip], "lan": True, "urls": [f"http://{ip}:8765", f"http://{h}:8765", "http://localhost:8765"], "data": "\\\\nas\\d\\見積\\【6】DATA"}
        for h, ip in (("PC-B", "10.0.0.2"), ("PC-A", "10.0.0.1"))])
    v = netcheck.discover(wait=0, force=True)
    assert [(x["host"], x["self"], x["ip"]) for x in v] == [("PC-A", True, "10.0.0.1"), ("PC-B", False, "10.0.0.2")]
    assert v[1]["url"] == "http://PC-B:8765" and v[1]["base"] == "\\\\nas\\d\\見積"
    netcheck._CACHE.update(at=0, val=[])
