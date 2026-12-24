"""シンクスの資料の OCR: 材質の O → 0、行がまるごと入ったサイズ(2026-12-23)"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import buy_quotes as bq  # noqa: E402
from quote.read_profiles import fix_grade, fix_size  # noqa: E402


def test_fix_grade():
    for a, b in {"C11O0P-1/4H": "C1100P-1/4H", "C11OOP-1/4H 6F": "C1100P-1/4H 6F", "A5O52P-H112": "A5052P-H112", "SUS3O3": "SUS303", "快削真鍮(C36O4)": "快削真鍮(C3604)",
                 "A5052P-O": "A5052P-O", "COVER": "COVER", "SUS304": "SUS304", "BOLT 10": "BOLT 10", "AOOO": "AOOO", "": ""}.items():
        assert fix_grade(a) == b, a
    assert fix_grade(None) is None


def test_fix_size():
    assert fix_size("C1100P-1/4H 8.00 X 15.00 X 440.00 2 0.050") == "8x15x440"
    assert fix_size("C1100P-1/4H 8.00 X 15.00 260.00 2 □0.030") == "8x15x260"
    for s in ("8x15x260", "8×15×260", "φ20x35", "10.50 X 20.00", "", None):
        assert fix_size(s) == s


def test_rows_are_fixed_when_read(tmp_path, monkeypatch):
    rows = [{"id": "1", "ocr": True, "supplier": "ｼﾝｸｽｺｰﾎﾟﾚｰｼｮﾝ", "name": "C11O0P-1/4H", "size": "C11O0P-1/4H 8.00 X 15.00 X 440.00 2 0.050"},
            {"id": "2", "ocr": True, "supplier": "ｼﾝｸｽｺｰﾎﾟﾚｰｼｮﾝ", "name": "C11O0P", "size": "C11O0P 8.00 X 9.00", "human_fields": ["name"]},
            {"id": "3", "ocr": True, "supplier": "見本商会", "name": "C11O0P"}]
    f = tmp_path / "b.jsonl"
    f.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    monkeypatch.setattr(bq, "STORE", f)
    monkeypatch.setattr(bq, "_market_rows", lambda: [])
    monkeypatch.setattr(bq, "_scope_edits", lambda: {})
    monkeypatch.setitem(bq._CACHE, "sig", None)
    r = {x["id"]: x for x in bq.all_quotes()}
    bq._CACHE["sig"] = None
    assert (r["1"]["name"], r["1"]["size"]) == ("C1100P-1/4H", "8x15x440")
    assert (r["2"]["name"], r["2"]["size"]) == ("C11O0P", "8x9") and r["3"]["name"] == "C11O0P"


def test_name_keeps_temper_digits():
    from quote.read_profiles import normalize
    f = lambda s: normalize({"name_raw": s, "qty": 1, "unit_price": 5, "amount": 5}, {})["name"]   # noqa: E731
    assert [f("A 7 O 7 5P-T651"), f("A7075 P-T651"), f("SUS 3 O 4 HP-N01"), f("SUS304HP-N"), f("A5052P-H34"), f("アルハイス 03"), f("C11QOP-1/4H"), f("A5052P-H112 注文")] == \
        ["A7075P-T651", "A7075P-T651", "SUS304HP-N01", "SUS304HP-N01", "A5052P-H34", "アルハイス", "C1100P-1/4H", "A5052P-H112"]


def test_reread_keeps_human_values():
    from quote import buy5_batch as b5
    old = [{"id": "b5:x:1:1", "page": 1, "qty": 1, "unit_price": 10, "name": "人", "human_fields": ["name"], "origin": "buy5", "bulk": True}, {"id": "b5:x:1:2", "page": 1, "qty": 2, "unit_price": 20, "name": "02"},
           {"id": "b5:x:1:3", "page": 1, "qty": 9, "unit_price": 99}]
    new = [{"page": 1, "qty": 1, "unit_price": 10, "name": "A5052P"}, {"page": 1, "qty": 2, "unit_price": 20, "name": "SUS304"}, {"page": 1, "qty": 3, "unit_price": 30, "name": "C1100P"}]
    r = {x["id"]: x for x in b5._merge(old, new)}
    assert "name" not in r["b5:x:1:1"] and r["b5:x:1:2"]["name"] == "SUS304"
    assert r["b5:x:1:r3"]["bulk"] and r["b5:x:1:3"] == {"id": "b5:x:1:3", "deleted": True}
    assert not any(x.get("deleted") for x in b5._merge(old, []))                 # 読めなかった時は、何も消さない
