"""仕入先の資料の図面: 見分ける・自動見積もりに入れる・一覧(2026-12-24)。資料は作り物"""
import json
import sys
from pathlib import Path

import fitz
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import buy5_batch as b5, buy_draw as bd, buy_quotes as bq, ingest  # noqa: E402


def _pdf(path):
    d = fitz.open()
    a = d.new_page(width=842, height=595)                                # 図面: 外枠 + 右下の表題欄
    a.draw_rect(fitz.Rect(40, 40, 802, 555)); a.draw_rect(fitz.Rect(560, 480, 802, 555)); a.draw_circle((300, 280), 90)
    b = d.new_page(width=595, height=842)                                # 見積書: 横に長い表
    for i in range(20):
        b.draw_line((50, 300 + i * 20), (545, 300 + i * 20))
    for x in (50, 200, 545):
        b.draw_line((x, 300), (x, 680))
    c = d.new_page(width=595, height=842)
    c.insert_text((60, 60), "notice")
    e = d.new_page(width=842, height=595)
    e.draw_rect(fitz.Rect(40, 40, 802, 555))
    d.save(path)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    buy, db, work = tmp_path / "buy", tmp_path / "db", tmp_path / "work"
    for d in (buy, db, work):
        d.mkdir()
    _pdf(buy / "0900000000-20260102030405678.pdf")
    monkeypatch.setattr(bq, "BUY", buy); monkeypatch.setattr(bq, "MARKET", tmp_path)
    for n, f in (("STORE", "q"), ("PROGRESS", "p"), ("SCOPE_EDIT", "s")):
        monkeypatch.setattr(bq, n, db / f)
    monkeypatch.setattr(bd, "PAGES", db / "pages"); monkeypatch.setattr(bd, "SENT", db / "sent"); monkeypatch.setattr(b5, "STATE", db / "st")
    monkeypatch.setattr(bq, "known_drawings", lambda: {"AB1": "f"})
    monkeypatch.setitem(bq._CACHE, "sig", None); monkeypatch.setitem(bq._VIEW, "sig", None)
    b5._RUN["loaded"] = False
    b5._SCAN.update(at=0.0, full=0.0, v=None)
    real = ingest.ingest_pdf
    monkeypatch.setattr(ingest, "ingest_pdf", lambda f, pc=None: real(f, work))
    yield buy, work
    bq._CACHE["sig"] = None
    b5._SCAN.update(at=0.0, full=0.0, v=None)


K = "0900000000-20260102030405678.pdf"


def test_find_send_once_and_mark(env):
    buy, work = env
    assert bd.look(bd._todo()) == 1 and bd.docs()[K]["d"] == [1, 4] and not bd._todo()
    rows = bq.list_rows()
    assert {(r["page"], r["status"], r["draw"], r["date"]) for r in rows} == {(1, "単価なし", True, "2026-01-02"), (4, "単価なし", True, "2026-01-02")}
    v = bq.view()["v"]
    assert bq.view()["v"] == v
    r = bd.to_quote([(K, 1), (K, 1)], "pc")
    assert len(r["new"]) == 1 and not r["errors"]
    j = next(work.rglob("*_p001.json"))
    assert json.loads(j.read_text(encoding="utf-8"))["provenance"]["buy_src"] == {"file": K, "page": 1}
    with fitz.open(j.with_suffix(".pdf")) as d:
        assert d.page_count == 1                                          # そのページだけ
    r = bd.to_quote([(K, 1), (K, 4)], "pc2")
    assert (len(r["new"]), r["skip"]) == (1, 1)                           # 2回目は入らない
    assert bq.view()["v"] != v and all(x["sent"]["by"] for x in bq.view()["rows"])
    assert (buy / K).exists()
    assert bd.to_quote([("../x.pdf", 1), (K, 9)], "pc")["errors"].__len__() == 2
    with pytest.raises(ValueError):
        bd.to_quote([(K, i) for i in range(99)], "pc")


def test_type_price_on_drawing_without_row(env):
    bd.look(bd._todo())
    bq.edit_rows([(f"d:4:{K}", {"drawing_no": "AB-1", "unit_price": 500})])
    r = {x["page"]: x for x in bq.list_rows()}
    assert r[4]["status"] == "一致" and r[4]["draw"] and r[4]["unit_price"] == 500 and r[1]["status"] == "単価なし"
    assert not bq.candidates("AB1", 1)[0]["unsure"]                      # 人が入れた値なので使う
    bq.edit_many([f"d:1:{K}"], {"ignored": True})
    assert {x["page"]: x["status"] for x in bq.list_rows()}[1] == "使わない"


def test_folder_is_not_read_when_nothing_changed(env, monkeypatch):
    buy, _ = env
    n, real = [0], b5._files
    monkeypatch.setattr(b5, "_files", lambda *a: n.__setitem__(0, n[0] + 1) or real(*a))
    b5.scan(); k = n[0]
    b5._SCAN["at"] = 0
    b5.scan()
    assert n[0] == k
    (buy / "new.pdf").write_bytes(b"%PDF")
    b5._SCAN["at"] = 0
    assert b5.scan()["total"] == 2 and n[0] > k
    d = b5.view()
    assert b5.view(d["v"]) == {"same": True, "v": d["v"], "state": d["state"]}


def test_grade_from_name():
    f = bq.grade_in
    assert [f("52S 切板 5x42"), f("304(NO1)切板"), f("アル(A5052P-H112) 10.00 X"), f("C1100P-1/4H 8.00"), f("ガイドPOM帯電"), f("支柱")] == ["52S", "SUS304", "A5052P-H112", "C1100P-1/4H", "POM", ""]


def test_same_content_is_counted_once(env, monkeypatch):
    """中身が同じ資料は片方だけ。数はページで数え、一覧の数と合う"""
    import shutil
    buy, _ = env
    monkeypatch.setattr(b5, "unread", lambda f: set())                    # 読み終わった後の数
    (buy / "取込" / "202601").mkdir(parents=True)
    shutil.copy(buy / K, buy / "copy - コピー.pdf"); shutil.copy(buy / K, buy / "取込" / "202601" / K)
    bd.look(bd._todo())
    v = b5.scan(True)
    rows = bq.list_rows()
    assert {r["file"] for r in rows} == {f"取込/202601/{K}"} and len(rows) == 2 and rows[0]["pn"] == 4 and rows[0]["doc_url"].endswith("&p=1")
    assert bq.page_counts(v["_files"]) == {"docs": 1, "pages": 4, "shown": 2, "rest": 2, "multi": 1, "dup": 2, "dup_pages": 8, "wait": 0, "pre": 0}
    bq.edit_rows([(f"d:1:取込/202601/{K}", {"unit_price": 3})])
    assert {r["file"] for r in bq.list_rows()} == {f"取込/202601/{K}"}
    (buy / "取込" / "202601" / K).unlink()
    b5.scan(True)
    assert bq.page_counts(b5.files_now())["pages"] >= 4


def test_unread_docs_are_listed_until_read(env):
    """解析前 = まだ読んでいない資料の全ページ。読み終わると、図面・明細のあるページだけが解析済みに残る(2026-12-24)"""
    import json
    buy, _ = env
    b5.scan(True)
    assert [(r["status"], r["page"], bool(r["pre"])) for r in bq.list_rows()] == [("解析前", 1, True)]      # ページ数をまだ見ていない間は1件
    bd.look(bd._todo())
    rows = bq.list_rows()
    assert [(r["page"], r["status"], bool(r["draw"])) for r in rows] == [(1, "解析前", True), (2, "解析前", False), (3, "解析前", False), (4, "解析前", True)]
    n = bq.page_counts(b5.files_now())
    assert (n["pages"], n["shown"], n["pre"], n["rest"]) == (4, 4, 4, 0)
    v = bq.view()["v"]
    bq.PROGRESS.write_text(json.dumps({"name": K, "status": b5.NONE, "at": "2026-12-24"}, ensure_ascii=False) + "\n", encoding="utf-8")
    assert [(r["page"], r["status"]) for r in bq.view()["rows"]] == [(1, "単価なし"), (4, "単価なし")] and bq.view()["v"] != v
    n = bq.page_counts(b5.files_now())
    assert (n["shown"], n["pre"], n["rest"]) == (2, 0, 2)


def test_assign_supplier_learns_the_sender(env, monkeypatch):
    """登録なしの資料に会社を割り当てる → 同じ送り元(ファイル名の頭)の資料が全部その会社に(2026-12-24)"""
    import shutil
    buy, _ = env
    monkeypatch.setattr(b5, "unread", lambda f: set())
    a, t = "0900000000-20260303030405678.pdf", "20260404030405678.pdf"
    _pdf(buy / a); _pdf(buy / t)
    with fitz.open(buy / a) as d:                                         # 中身は別の資料
        d[2].insert_text((90, 90), "a"); d.save(buy / "x.pdf")
    shutil.move(buy / "x.pdf", buy / a)
    with fitz.open(buy / t) as d:
        d[2].insert_text((90, 90), "t"); d.save(buy / "x.pdf")
    shutil.move(buy / "x.pdf", buy / t)
    bd.look(bd._todo()); b5.scan(True)
    bq.save_supplier("見本商店", scope={"machining": True}, exact=True)
    bq.save_supplier("別の会社", exact=True)
    v = bq.view()
    assert v["noreg"] == 6 and all(r["noreg"] for r in v["rows"]) and {x["name"]: x["n"] for x in v["sup"]}["見本商店"] == 0
    rows, learned = bq.save_edits([(f"d:1:{K}", {"supplier": "見本商店"})])
    assert rows == [] and [(x["sender"], x["supplier"]) for x in learned] == [("電話 0900000000", "見本商店")]
    v = bq.view()
    assert v["noreg"] == 2 and {x["name"]: x["n"] for x in v["sup"]}["見本商店"] == 4                   # 同じ送り元の別の資料も
    assert bq.supplier_scope("見本商店")[0]["machining"]
    rows, learned = bq.save_edits([(f"d:1:{t}", {"supplier": "見本商店"})])                             # 日時だけの名前: その資料だけ
    v = bq.view()
    assert not learned and v["noreg"] == 1 and {r["status"] for r in v["rows"]} == {"単価なし"}
    rows, learned = bq.save_edits([(f"d:4:{a}", {"supplier": "別の会社"})])                             # もう覚えている送り元: そのページだけ変える
    n = {x["name"]: x["n"] for x in bq.view()["sup"]}
    assert not learned and (n["見本商店"], n["別の会社"]) == (4, 1)
    bq.save_edits([(f"d:4:{t}", {"supplier": "知らない会社"})])
    assert bq.view()["noreg"] == 1 and not any(x["name"] == "知らない会社" and not x.get("new") for x in bq.supplier_table(True))      # 一覧に無い名前は、登録なしのまま


def test_human_supplier_beats_the_read_one(env):
    bq.save_supplier("甲", exact=True); bq.save_supplier("乙", exact=True)
    bq.add_rows([{"id": "1", "supplier": "甲", "supplier_raw": "甲", "unit_price": 1, "file": "z.pdf"}, {"id": "2", "unit_price": 1, "file": "0911111111-20260102030405678.pdf"}])
    bq.save_edits([("1", {"supplier": "乙"})])
    r = {x["id"]: x["supplier"] for x in bq.all_quotes()}
    assert r == {"1": "乙", "2": "電話 0911111111"}
    bq.add_rows([{"id": "3", "supplier": "読み違いの社名", "unit_price": 1, "file": "0911111111-20260202030405678.pdf"}])
    assert [x["supplier"] for x in bq.save_edits([("2", {"supplier": "甲"})])[1]] == ["甲"]
    assert {x["id"]: x["supplier"] for x in bq.all_quotes()} == {"1": "乙", "2": "甲", "3": "甲"}


def test_csv_alias_exact_only():
    ed = {"a": {"name": "見本精密", "aliases": ["ﾐﾎﾝｾｲﾐﾂ", "0922222222"], "src": "csv"}, "b": {"name": "履歴あり0933333333", "aliases": [], "src": "csv"}, "c": {"name": "丙", "aliases": ["0933333333"]}}
    f = lambda x: (bq.registered(x, ed) or {}).get("name")   # noqa: E731
    assert [f("ミホンセイミツ"), f("電話 0922-22-2222"), f("ミホンセイミツ福岡"), f("履歴あり0933333333"), f("電話 0944444444"), f(None)] == ["見本精密", "見本精密", None, "丙", None, None]
    del ed["c"]
    assert f("履歴あり0933333333") is None
