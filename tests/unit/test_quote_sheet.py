"""見積書出力(quote_sheet)の確認。型は tests/unit の中で作る小さな Excel(押印の画像は無い)"""
import io
from datetime import date

import openpyxl
import pytest

from quote import quote_sheet as qs


def _template() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "見積"
    ws["C3"] = "客先"; ws["D4"] = "担当者名"; ws["H1"] = "アプリ出力固有番号"; ws["H2"] = "見積り作成日"; ws["H3"] = "出力日"
    ws["C6"] = "受渡期日"
    ws["C11"] = "見積りタイトル"; ws["C12"] = "合計金額"
    for c, t in zip("CDEFGH", ["図面番号", "品名", "数量", "単価", "金額", "備考"]):
        ws[f"{c}13"] = t
    for i in range(14, 19):
        ws[f"B{i}"] = i - 13
    ws["D19"] = "小計"
    ws["G19"] = "=SUM(G14:G18)"
    b = io.BytesIO(); wb.save(b); return b.getvalue()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(qs, "QUOTE_OUT", tmp_path / "out")
    monkeypatch.setattr(qs, "FORMS", tmp_path / "out" / "fmt")
    monkeypatch.setattr(qs, "HISTORY", tmp_path / "h.jsonl")
    monkeypatch.setattr(qs, "CUST_INFO", tmp_path / "ci.yaml")
    from quote import customers as _c
    (tmp_path / "cu.yaml").write_text("customers: []\n", encoding="utf-8")
    monkeypatch.setattr(_c, "FILE", tmp_path / "cu.yaml")
    monkeypatch.setattr(qs, "_master_names", lambda: {"株式会社テスト": ["テスト"]})
    return tmp_path


def test_analyze_and_export(env):
    mp = qs.analyze(_template())
    assert mp["blocks"][0]["rows"] == 5 and mp["blocks"][0]["subtotal"] == "G19"
    assert mp["fields"]["customer"]["cells"] == ["C3"] and mp["fields"]["total"]["cells"] == ["D12"]
    r = qs.register("テスト型", "a.xlsx", _template())
    qs.customer_save("株式会社テスト", {"staffs": "山田", "delivery": "打合せ", "format": r["id"]})
    rows = [{"id": f"x{i}", "customer": "株式会社テスト", "contact": "", "drawing_no": f"D-{i}", "part_name": "板", "qty": 2, "unit_price": 100.0, "amount": 200.0}
            for i in range(7)]
    pl = qs.plan(rows)
    assert pl["ready"] and pl["groups"][0]["contact"] == "山田" and pl["groups"][0]["files"] == 2
    res = qs.export(rows, today=date(2026, 12, 20))
    assert len(res["files"]) == 2 and "20261220" in res["files"][0]["name"]
    ws = openpyxl.load_workbook(res["files"][0]["path"], data_only=True).active
    assert ws["C3"].value == "株式会社テスト 御中" and ws["D4"].value == "山田様" and ws["D12"].value is not None
    assert ws["C14"].value == "D-0" and ws["G14"].value == 200 and ws["C18"].value == "D-4"


def test_csv_import(env):
    r = qs.customers_import("客先名,敬称,担当者,有効期限\r\n株式会社テスト,様,A;B,2週間\r\n新規株式会社,,C,\r\n")
    assert r["added"] == 1 and r["updated"] == 1
    c = {x["name"]: x for x in qs.customers_list()}
    assert c["株式会社テスト"]["staffs"] == ["A", "B"] and c["新規株式会社"]["staffs"] == ["C"]


def test_edit_cell(env):
    r = qs.register("型", "a.xlsx", _template())
    mp = qs.load_mapping(r["id"])
    assert "H2" in mp["fields"]["quote_date"]["cells"]
    qs.edit_cell(r["id"], "H2", remove="f:quote_date")
    assert "quote_date" not in qs.load_mapping(r["id"])["fields"]
    qs.edit_cell(r["id"], "H5", add="quote_date")
    assert qs.load_mapping(r["id"])["fields"]["quote_date"]["cells"] == ["H5"]
    assert 'data-k="f:customer"' in qs.preview_html(open(qs.FORMS.joinpath(r["id"], "見積書の型.xlsx"), "rb").read(), qs.load_mapping(r["id"]))


def test_customers_xlsx_roundtrip(env):
    qs.customer_save("株式会社テスト", {"staffs": "A;B", "validity": "2週間"})
    data = qs.customers_xlsx()
    ws = openpyxl.load_workbook(io.BytesIO(data)).active
    ws["A3"] = "新規株式会社"; ws["C3"] = "C"
    b = io.BytesIO(); ws.parent.save(b)
    r = qs.customers_import_xlsx(b.getvalue())
    assert r["added"] == 1 and r["updated"] == 1
    assert qs.customers_xlsx(True)


def test_quote_no_from_template_file_name(env):
    r = qs.register("テスト型", "御見積書(標準).xlsx", _template())
    qs.customer_save("株式会社テスト", {"staffs": "山田", "format": r["id"]})
    rows = [{"id": f"x{i}", "customer": "株式会社テスト", "contact": "", "drawing_no": f"D-{i}", "part_name": "板", "qty": 1, "unit_price": 100.0, "amount": 100.0}
            for i in range(7)]
    res = qs.export(rows, today=date(2026, 12, 21))
    nos = [f["quote_no"] for f in res["files"]]
    assert nos == ["御見積書標準_20261221-01", "御見積書標準_20261221-02"]          # 1通ごとに その日の通し番号
    assert res["files"][0]["name"].startswith("御見積書標準_20261221-01")
    assert qs.export(rows[:1], today=date(2026, 12, 21))["files"][0]["quote_no"].endswith("-03")
    assert qs.export(rows[:1], today=date(2026, 12, 22))["files"][0]["quote_no"].endswith("_20261222-01")


def test_ai_request_runs_and_reflects(env, monkeypatch):
    from quote import agent_runner
    r = qs.register("型", "a.xlsx", _template())
    calls = []

    def fake(tag, msg, on_done=None, max_minutes=30):
        calls.append((tag, msg))
        on_done(0, "logs/x.log", None)                  # すぐ終わった(割り振りは問題なし)
        return {"started": True, "message": "ok", "log": "logs/x.log"}
    monkeypatch.setattr(agent_runner, "run_task", fake)
    monkeypatch.setattr(qs, "BASE", env)
    out = qs.ai_request(r["id"])
    assert out["started"] and calls and "解析依頼.md" in calls[0][1]
    f = [x for x in qs.list_forms() if x["id"] == r["id"]][0]
    assert f["ai"]["state"] == "ok" and f["ai"]["log"] == "logs/x.log"


def test_own_staff_and_no_company(env, monkeypatch):
    monkeypatch.setattr(qs, "OWN_STAFF", env / "own.json")
    assert qs.own_staff_save(["山田", "山田", " 田中 "])["staffs"] == ["山田", "田中"]
    tpl = _template()
    import openpyxl as ox
    wb = ox.load_workbook(io.BytesIO(tpl)); ws = wb.active; ws["H5"] = "弊社担当"; ws["H6"] = "TEL 0978-00-0000"
    b = io.BytesIO(); wb.save(b)
    r = qs.register("型", "見積.xlsx", b.getvalue())
    assert "staff" in qs.load_mapping(r["id"])["fields"]
    qs.customer_save("株式会社テスト", {"format": r["id"]})
    rows = [{"id": "x1", "customer": "株式会社テスト", "contact": "", "drawing_no": "D-1", "part_name": "板", "qty": 1, "unit_price": 100.0, "amount": 100.0}]
    pl = qs.plan(rows)
    assert pl["own_staffs"] == ["山田", "田中"] and pl["groups"][0]["staff"] == ""
    res = qs.export(rows, over={pl["groups"][0]["key"]: {"staff": "田中"}}, today=date(2026, 12, 21))
    ws2 = ox.load_workbook(res["files"][0]["path"]).active
    cells = [ws2[a].value for a in qs.load_mapping(r["id"])["fields"]["staff"]["cells"]]
    assert any("田中" in str(v) for v in cells)
    assert qs.own_staff()["last"] == "田中"


def test_title_category_and_address(env):
    r = qs.register("型", "見積.xlsx", _template())
    qs.customer_save("株式会社テスト", {"format": r["id"], "honorific": "御中"})
    rows = [{"id": "x1", "customer": "株式会社テスト", "contact": "", "category": "治具", "drawing_no": "A-1", "part_name": "板", "qty": 1, "unit_price": 100.0, "amount": 100.0},
            {"id": "x2", "customer": "株式会社テスト", "contact": "", "category": "カバー", "drawing_no": "A-2", "part_name": "板", "qty": 1, "unit_price": 100.0, "amount": 100.0}]
    g = qs.plan(rows)["groups"][0]
    assert g["title_category"] == "治具・カバー" and g["customer_line"] == "株式会社テスト 御中"
    over = {g["key"]: {"title_mode": "category", "customer_line": "株式会社テスト 生産技術部 御中"}}
    g2 = qs.plan(rows, over)["groups"][0]
    assert g2["title"] == "治具・カバー" and g2["customer_line"] == "株式会社テスト 生産技術部 御中"
    g3 = qs.plan(rows, {g["key"]: {"title_mode": "custom", "title": "特注品"}})["groups"][0]
    assert g3["title"] == "特注品"
    res = qs.export(rows, over=over, today=date(2026, 12, 21))
    import openpyxl as ox
    ws = ox.load_workbook(res["files"][0]["path"]).active
    vals = [str(c.value) for row in ws.iter_rows() for c in row if c.value is not None]
    assert any("生産技術部" in v for v in vals)
