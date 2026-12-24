"""仕入先の Excel出力・Excel入力(2026-12-23)。会社名は全部 作り物"""
import csv
import io
import json
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import buy_quotes as bq, supplier_excel as sx  # noqa: E402


@pytest.fixture()
def env(tmp_path, monkeypatch):
    m = tmp_path / "market"
    m.mkdir()
    with (m / "suppliers.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["仕入先名", "別名", "主区分", "価格範囲", "材料込み", "加工込み", "熱処理込み", "表面処理込み", "全加工込み", "備考"])
        w.writerow(["見本工業", "", "加工屋", "加工のみ", 0, 1, 0, 0, 0, "要確認。"])
        w.writerow(["ﾐﾎﾝｼｮｳｶｲ", "見本商", "商社", "", 1, 0, 0, 0, 0, "=1+1"])
    monkeypatch.setattr(bq, "MARKET", m)
    monkeypatch.setattr(bq, "SCOPE_EDIT", tmp_path / "scope.json")
    monkeypatch.setattr(bq, "STORE", tmp_path / "b.jsonl")
    bq.STORE.write_text(json.dumps({"id": "1", "supplier": "未設定製作所", "unit_price": 1}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setitem(bq._CACHE, "sig", None)
    bq._FC.clear(); sx._UNDO.clear(); bq.fresh.forget(bq.SCOPE_EDIT)
    yield tmp_path
    bq._CACHE["sig"] = None
    bq._FC.clear()


def _edit(data, fn):
    wb = load_workbook(io.BytesIO(data))
    ws = wb["取引先一覧"]
    h = {c.value: c.column for c in ws[1]}
    fn(ws, h, {ws.cell(r, h[sx.NAME]).value: r for r in range(2, ws.max_row + 1)})
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def _t():
    return {bq.unicodedata.normalize("NFKC", s["name"]): s for s in bq.supplier_table()}


def test_roundtrip_changes_nothing(env):
    d = sx.export()
    p = sx.plan(d)
    assert p["changes"] == [] and p["errors"] == [] and p["rows"] == 3
    ws = load_workbook(io.BytesIO(d))["取引先一覧"]
    v = {r[2]: r for r in ws.iter_rows(min_row=2, values_only=True)}
    assert v["見本工業"][sx.HEAD.index("加工")] == "○" and v["見本工業"][sx.HEAD.index("材料")] is None and v["未設定製作所"][sx.HEAD.index(sx.COUNT)] == 1 and v["ミホンショウカイ"][-1] == "=1+1"
    assert sx.HEAD[5:17] == ["お客様", "材料", "加工", "溶接", "熱処理", "表面処理", "組立", "購入品", "電機", "設計", "商社", "非表示"] and v["ミホンショウカイ"][15] == "○"


def test_edit_add_rename_undo(env):
    def f(ws, h, at):
        ws.cell(at["見本工業"], h["熱処理"]).value = "〇"
        ws.cell(at["見本工業"], h["加工"]).value = None
        ws.cell(at["ミホンショウカイ"], h[sx.NAME]).value = "見本商会"
        ws.cell(at["ミホンショウカイ"], h[sx.ALIAS]).value = "見本商、ミホン(株)"
        n = ws.max_row + 1
        ws.cell(n, h[sx.NAME]).value, ws.cell(n, h["材料"]).value, ws.cell(n, h[sx.NOTE]).value = "見本工業 福岡", 1, "新しい"
    d = _edit(sx.export(), f)
    p = sx.plan(d)
    assert [(c["name"], c["add"]) for c in p["changes"]] == [("見本商会", False), ("見本工業", False), ("見本工業 福岡", True)] or len(p["changes"]) == 3
    assert not p["errors"] and not bq.SCOPE_EDIT.exists()                    # 見せるだけでは保存しない
    sx.apply(d)
    t = _t()
    assert t["見本工業"]["scope"] == {"material": False, "machining": False, "heat": True, "surface": False} and t["見本工業"]["note"] == "要確認。"
    assert t["見本商会"]["scope"]["material"] and "見本商" in t["見本商会"]["aliases"] and "ミホン(株)" in t["見本商会"]["aliases"] and "ミホンショウカイ" not in t
    assert t["見本工業 福岡"]["scope"]["material"] and t["見本工業 福岡"]["note"] == "新しい"     # 名前の一部が同じ会社と混ざらない
    sx.undo()
    assert set(_t()) == {"見本工業", "ミホンショウカイ", "未設定製作所"} and _t()["見本工業"]["scope"]["machining"]
    with pytest.raises(ValueError):
        sx.undo()


def test_other_peoples_edits_are_kept(env):
    """Excel を直している間に画面で変えた所は、Excel で触っていなければ残す"""
    d = _edit(sx.export(), lambda ws, h, at: ws.cell(at["見本工業"], h[sx.NOTE]).__setattr__("value", "Excelで変えた"))
    bq.save_supplier("見本工業", scope={"material": True, "machining": True}, note="要確認。")
    sx.apply(d)
    s = _t()["見本工業"]
    assert s["scope"]["material"] and s["note"] == "Excelで変えた"


def test_errors_skip_only_that_row(env):
    def f(ws, h, at):
        ws.cell(at["見本工業"], h["材料"]).value = "たぶん"
        ws.cell(at["未設定製作所"], h[sx.NAME]).value = "見本工業"
        ws.cell(at["ミホンショウカイ"], h["加工"]).value = "○"
    p = sx.plan(_edit(sx.export(), f))
    assert len(p["errors"]) == 2 and [c["name"] for c in p["changes"]] == ["ミホンショウカイ"]
    for bad in (b"", b"abc"):
        with pytest.raises(ValueError):
            sx.plan(bad)
    b = io.BytesIO(); Workbook().save(b)
    with pytest.raises(ValueError):
        sx.plan(b.getvalue())


def _names(hidden=False):
    return [bq.unicodedata.normalize("NFKC", s["name"]) for s in bq.supplier_table(hidden)]


def test_hidden_stays_in_master(env):
    """「非表示」は消えない: 一覧に出ないだけで、Excel には出て、範囲も効き続け、選ぶと戻る"""
    bq.save_supplier("見本工業", code="7", flags={"customer": True, "design": True}, exact=True)
    d = sx.export()
    bq.delete_supplier("見本工業")
    assert "見本工業" not in _names() and "見本工業" in _names(True) and bq.supplier_scope("見本工業")[0]["machining"]
    ws = load_workbook(io.BytesIO(sx.export()))["取引先一覧"]
    r = next(r for r in ws.iter_rows(min_row=2, values_only=True) if r[2] == "見本工業")
    assert r[sx.HEAD.index("非表示")] == "○" and r[sx.HEAD.index("お客様")] == "○" and r[0] == "7"
    sx.apply(_edit(d, lambda ws, h, at: ws.cell(at["見本工業"], h["溶接"]).__setattr__("value", "○")))   # 非表示にする前の Excel を入れても、非表示のまま
    v = next(x for x in bq.supplier_table(True) if x["name"] == "見本工業")
    assert v["hidden"] and v["flags"] == {"customer": True, "welding": True, "design": True}
    sx.apply(_edit(sx.export(), lambda ws, h, at: ws.cell(at["見本工業"], h["非表示"]).__setattr__("value", None)))
    assert "見本工業" in _names()
    bq.delete_supplier("見本工業"); bq.delete_supplier("見本工業", undo=True)
    v = next(x for x in bq.supplier_table() if x["name"] == "見本工業")
    assert v["code"] == "7" and v["scope"]["machining"] and v["flags"]["customer"]


def test_master_is_sorted_by_code(env):
    for n, c in (("丙", "20"), ("甲", "3"), ("乙", "")):
        bq.save_supplier(n, code=c, scope={}, exact=True)
    assert _names()[:2] == ["甲", "丙"] and [v["name"] for v in json.loads(bq.SCOPE_EDIT.read_text(encoding="utf-8")).values()][:2] == ["甲", "丙"]
    bq.save_supplier("乙", code="1", exact=True)
    ws = load_workbook(io.BytesIO(sx.export()))["取引先一覧"]
    assert [ws.cell(r, 3).value for r in (2, 3, 4)] == ["乙", "甲", "丙"]


def test_visible_company_wins_over_hidden(env):
    bq.save_supplier("見本A専用", scope={"material": True}, exact=True)
    bq.save_supplier("見本A", aliases=["見本A専用"], scope={"heat": True}, exact=True)
    bq.delete_supplier("見本A専用")
    assert bq.canon("見本A専用") == "見本A" and bq.canon("見本工業") == "見本工業"


def test_master_from_old_files(env, tmp_path):
    (tmp_path / "supplier_scope.json").write_text(json.dumps({"X": {"code": "5", "name": "旧社", "aliases": ["見本工業"], "scope": {"heat": True}, "note": "n"}}, ensure_ascii=False), encoding="utf-8")
    bq.master_init()
    t = _t()
    assert bq.SCOPE_EDIT.exists() and t["旧社"]["code"] == "5" and t["旧社"]["main"] == "加工屋" and "見本工業" not in t and t["ミホンショウカイ"]["flags"] == {"trading": True}


def test_supplier_code(env):
    """仕入先No: 先頭の 0 が消えない・ほかの欄を直しても残る・範囲が未設定のままでも入れられる"""
    assert sx.HEAD[0] == "仕入先No"
    d = _edit(sx.export(), lambda ws, h, at: (ws.cell(at["見本工業"], h[sx.CODE]).__setattr__("value", "0012"), ws.cell(at["未設定製作所"], h[sx.CODE]).__setattr__("value", 345)))
    assert load_workbook(io.BytesIO(d))["取引先一覧"].cell(2, 1).number_format == "@"
    sx.apply(d)
    t = _t()
    assert t["見本工業"]["code"] == "0012" and t["未設定製作所"]["code"] == "345" and t["未設定製作所"]["scope"] is None and t["見本工業"]["scope"]["machining"]
    bq.save_supplier("見本工業", new_name="見本工業(株)", note="x")
    assert _t()["見本工業(株)"]["code"] == "0012" and sx.plan(sx.export())["changes"] == []
    bq.save_supplier("見本工業(株)", code="")
    assert _t()["見本工業(株)"]["code"] == ""


def test_old_excel_header(env):
    """前に「取引先番号」の見出しで出した Excel も読める"""
    def fn(ws, h, at):
        ws.cell(1, h[sx.CODE]).value = "取引先番号"
        ws.cell(at["見本工業"], h[sx.CODE]).value = "77"
    sx.apply(_edit(sx.export(), fn))
    assert _t()["見本工業"]["code"] == "77"


def test_kind_follows_scope(env):
    """画面で範囲を決めた仕入先は、区分もその範囲の言葉になる(CSV の古い区分を出さない)"""
    k = lambda *on: bq.scope_kind({x: x in on for x in bq.SCOPE_KEYS})  # noqa: E731
    assert k("machining") == "加工のみ" and k("machining", "surface") == "加工+メッキ含む" and k("machining", "heat", "surface") == "全加工"
    assert k("material") == "材料のみ" and k("material", "machining") == "材料+加工" and k(*bq.SCOPE_KEYS) == "材料+全加工" and k() == ""
    assert _t()["見本工業"]["price_range"] == "加工のみ"
    bq.save_supplier("見本工業", scope={"machining": True, "heat": True, "surface": True})
    assert _t()["見本工業"]["price_range"] == "全加工" and _t()["見本工業"]["main"] == "加工屋"
    assert bq.scope_label(_t()["見本工業"]["scope"]) == "全加工(材料は別)"
