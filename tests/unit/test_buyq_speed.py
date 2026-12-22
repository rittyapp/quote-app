"""仕入れ見積もり: まとめて保存・仕入先の範囲の控え(2026-12-22)"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import buy_quotes as bq, fresh  # noqa: E402


def test_edit_rows_and_scope_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(bq, "STORE", tmp_path / "q.jsonl")
    monkeypatch.setattr(bq, "SCOPE_EDIT", tmp_path / "s.json")
    monkeypatch.setattr(bq, "MARKET", tmp_path)
    monkeypatch.setattr(bq, "_CACHE", {"sig": None, "rows": []})
    monkeypatch.setattr(fresh, "TTL", 60.0)                     # 更新時刻を長く覚えていても、自分の保存はすぐ効く
    bq.STORE.write_text("".join(json.dumps({"id": f"q{i}", "drawing_no": f"AB-{i:03d}", "unit_price": 100, "supplier": "甲"}, ensure_ascii=False) + "\n" for i in range(3)), encoding="utf-8")
    assert len(bq.all_quotes()) == 3 and bq.supplier_scope("甲") == (None, "")
    bq.edit_rows([("q0", {"qty": 5}), ("q2", {"qty": 7})])
    assert [r.get("qty") for r in bq.all_quotes()] == [5, None, 7]
    bq.save_supplier("甲", scope={"material": True})
    assert bq.supplier_scope("甲")[0]["material"] is True
