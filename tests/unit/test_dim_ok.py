"""一覧の「寸法確認」をダブルクリックで消す(2026-12-23)"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import dimcheck as dc  # noqa: E402


def test_confirm_hides_until_size_changes():
    rec = {"dimensions": {"finished_sizes": [10, 20, 33]}, "dimcheck": {"v": dc.VERSION, "src": "two", "nums": [10, 20, 30, 1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12]}}
    assert dc.view(rec)["miss"] == [33]
    dc.set_ok(rec, True, "pc")
    assert dc.view(rec) is None and rec["dimensions"]["finished_sizes"] == [10, 20, 33]
    rec["dimensions"]["finished_sizes"] = [10, 20, 34]                 # 解析し直して寸法が変わった → また確かめる
    assert dc.view(rec)["miss"] == [34]
    rec["dimensions"]["finished_sizes"] = [10, 20, 33]
    dc.set_ok(rec, False)
    assert dc.view(rec)["miss"] == [33]
