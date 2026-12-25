"""一覧の「解析日時」= 全部終わった時刻、「変更日時」= 人かAIが最後に変えた時刻(2026-12-25)"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import store  # noqa: E402

P = Path("X/A_p001.json")


def rec(**k):
    return {"id": "A_p001", "provenance": {"processed_at": "2026-12-20T09:00:00"}, "extraction": {"status": "DONE", "at": "2026-12-20T10:00:00", "by": "x"}, **k}


def test_done_at_is_the_last_automatic_input(monkeypatch):
    monkeypatch.setattr(store, "_ai_time", lambda r, p: (r.get("extraction") or {}).get("at"))
    assert store.tab_times(rec(), P)["done_at"] == "2026-12-20T10:00:00"
    web = {"hakudo": {"items": {"a": {"at": "2026-12-20T10:03:00"}}, "fail_log": [{"at": "2026-12-20T10:04:00"}]}, "shinx": {"items": {}, "auto_fail": {"at": "2026-12-20T10:07:00"}}, "misumi": {"items": {"b": {"at": "2099-01-01T00:00:00"}}}}
    t = store.tab_times(rec(material_quote_web=web), P)
    assert t["done_at"] == "2026-12-20T10:07:00" and t["analyzed_at"] == "2026-12-20T10:00:00"      # 取れなかった記録も入れる。未来の時刻は使わない
    assert store.tab_times(rec(material_quote_web=web, extraction={"status": "TODO"}), P)["done_at"] is None


def test_changed_by_human_or_ai(monkeypatch):
    monkeypatch.setattr(store, "_ai_time", lambda r, p: (r.get("extraction") or {}).get("at"))
    monkeypatch.setattr(store, "processed_at", lambda r, p: "2026-12-20T09:00:00")
    assert store.updated_at(rec(), P) == ("2026-12-20T10:00:00", "AIの読み取り")
    assert store.updated_at(rec(adjust_history=[{"at": "2026-12-21T08:00:00", "by": "user"}]), P)[1] == "人の金額調整"
    assert store.updated_at(rec(adjust_history=[{"at": "2026-12-21T07:30:00", "by": "Claude"}]), P) == ("2026-12-21T07:30:00", "AIの金額入力")
