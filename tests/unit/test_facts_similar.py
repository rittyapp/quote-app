"""読み取り内容の訂正(facts)・類似図面(similar)・一覧の並び(store.newest_first)。"""
import copy
import json
from pathlib import Path

import pytest

from quote import facts, similar, store
from quote.estimate import Estimator

ROOT = Path(__file__).resolve().parents[2]


def ex(name):
    return json.loads((ROOT / "examples" / f"{name}.json").read_text(encoding="utf-8"))


def test_fact_patch_logs_history_and_recalcs():
    rec = copy.deepcopy(ex("20210225142150447_0015_p001"))
    before = Estimator().apply(copy.deepcopy(rec))["estimate"]["unit_price"]
    ch = facts.apply_patch(rec, {"drawing_no": "637-A", "finished_sizes": "40 × 60 × 120"}, note="図番の読み違い")
    assert {c["field"] for c in ch} == {"drawing_no", "finished_sizes"}
    assert rec["header"]["drawing_no"] == "637-A"
    assert rec["dimensions"]["finished_sizes"] == [40, 60, 120]
    assert rec["fact_edits"][0]["old"] == "637" and rec["fact_edits"][0]["note"] == "図番の読み違い"
    assert Estimator().apply(rec)["estimate"]["unit_price"] != before


def test_fact_patch_same_value_is_noop():
    rec = copy.deepcopy(ex("20210225142150447_0015_p001"))
    assert facts.apply_patch(rec, {"drawing_no": rec["header"]["drawing_no"]}) == []
    assert "fact_edits" not in rec


def test_fact_patch_rejects_unknown_code():
    rec = copy.deepcopy(ex("20210225142150447_0015_p001"))
    with pytest.raises(ValueError):
        facts.apply_patch(rec, {"grade": "謎の材質"})
    with pytest.raises(ValueError):
        facts.apply_patch(rec, {"estimate": 1})          # 価格は訂正の対象外


def test_grade_raw_fills_code_and_resolve_reason():
    rec = copy.deepcopy(ex("20210225142150447_0015_p001"))
    rec["quality"]["review_reasons"] = ["材質の確認"]
    ch = facts.apply_patch(rec, {"grade_raw": "SUS304"}, resolved=["材質の確認"])
    assert rec["material"]["grade"] == "SUS304"
    assert any(c["by"] == "auto" for c in ch)
    assert rec["quality"]["review_reasons"] == [] and rec["quality"]["status"] == "OK"


def test_similar_finds_same_drawing_no_and_ranks():
    a = ex("20210225142150447_0018_p001")   # 640a センサーホルダー
    b = ex("20210225142150447_0019_p001")   # 641a 同形状
    other = ex("20210226090648468_p002")     # 超硬ノズル
    rep = copy.deepcopy(a); rep["id"] = "repeat"
    res = similar.find_similar(a, [(b, "work"), (other, "work"), (rep, "done")])
    assert res["same_no"][0]["id"] == "repeat"
    assert res["similar"][0]["id"] == b["id"]
    assert all(r["id"] != other["id"] for r in res["similar"])


def test_newest_first():
    rows = [{"id": "A_p001", "folder": "A", "processed_at": "2026-10-01T10:00:00"},
            {"id": "B_p002", "folder": "B", "processed_at": "2026-10-21T10:00:00"},
            {"id": "B_p001", "folder": "B", "processed_at": "2026-10-21T10:00:01"}]
    assert [r["id"] for r in store.newest_first(rows)] == ["B_p001", "B_p002", "A_p001"]


def test_material_db_reproduces_verified_rows():
    """材料屋DB の確認済み行を今の材料ルールが ±20% で再現できること(ルールを実績に寄せ続けるための見張り)。"""
    from quote import material_db
    est = Estimator()
    rows = [r for r in material_db.compare(est, material_db.load(include_market=False)) if r["status"] == "verified"]
    assert rows, "db/material_prices.jsonl に確認済みの行が無い"
    bad = [(r["supplier"], r["sizes_mm"], r["ratio"]) for r in rows if not 0.8 <= r["ratio"] <= 1.25]
    assert len(bad) <= len(rows) // 4, bad


def test_finish_of():
    from quote.material_db import finish_of
    assert finish_of("フライス6面加工") == "6F" and finish_of("フライス4側面加エ") == "4F"
    assert finish_of("SS400 SG研磨 6F") == "6F+TG" and finish_of("切板") == "CUT"


def test_page_kind_basic():
    from quote.page_kind import classify
    mk = lambda texts, h=1000: {"h": h, "rows": [{"text": t, "cy": 50 + i * 5} for i, t in enumerate(texts)]}  # noqa: E731
    assert classify(mk(["御見積書", "単価", "金額", "合計 41,600"]))["kind"] == "supplier_quote"
    assert classify(mk(["注文請書", "数量"]))["kind"] == "order_ack"
    drw = ["尺度 1:1", "第三角法", "材質 SS400", "図番 A-1", "設計", "検図"] + ["12", "φ6", "R5", "C0.5", "100", "45"] * 4
    assert classify(mk(drw))["kind"] == "drawing"
    assert classify(mk(drw + ["@1,350", "単価"]))["kind"] == "drawing_priced"


def test_paths_new_layout():
    from quote import paths
    if paths.DATA.name.startswith("【6】"):
        assert paths.WORK.parent == paths.BASE and paths.OUT.name in ("【4】提出用見積もり", "【4】見積もり")


def test_supplier_quote_user_values(tmp_path):
    """仕入れ見積もり: AI値とユーザー値を両方持ち、使う値はユーザー値。AI値に戻せる。除外・追加ができる。"""
    from quote import supplier_quotes as sq
    p = tmp_path / "edits.jsonl"
    ai = [{"name": "YH75切板", "grade": "C3604", "unit_price": 2367, "qty": 18}, {"name": "送料", "unit_price": 500}]
    sq.add_edit("record", "a.pdf", 1, {"grade": "A7075", "unit_price": "2,367"}, n=0, ai={"grade": "C3604"}, note="アルミ", path=p)
    sq.add_edit("delete", "a.pdf", 1, n=1, path=p)
    sq.add_edit("add", "a.pdf", 1, {"name": "追加行", "unit_price": "1000", "sizes_mm": "10 x 44 x 500"}, n="u1", path=p)
    sq.add_edit("page", "a.pdf", 1, {"page_kind": "supplier_quote", "supplier_name": "白銅"}, path=p)
    m = sq.merge_page("a.pdf", 1, ai, {"page_kind": "other", "supplier_name": None}, sq.load_edits(p))
    r0, r1, r2 = m["records"]
    assert r0["grade"] == "A7075" and r0["_ai"]["grade"] == "C3604" and "grade" in r0["_user"]
    assert r1["_deleted"] and r2["_src"] == "user" and r2["sizes_mm"] == [10, 44, 500]
    assert m["page"]["page_kind"] == "supplier_quote" and m["page"]["_ai"]["page_kind"] == "other"
    sq.add_edit("record", "a.pdf", 1, {"grade": None}, n=0, path=p)            # AI値に戻す
    assert sq.merge_page("a.pdf", 1, ai, {}, sq.load_edits(p))["records"][0]["grade"] == "C3604"
    with pytest.raises(ValueError):
        sq.add_edit("page", "a.pdf", 1, {"page_kind": "謎"}, path=p)


def test_ingest_dedupes_case_insensitive(tmp_path, monkeypatch):
    """同じPDFを2回取り込もうとしない(Windows/NAS の *.pdf と *.PDF)。"""
    from quote import ingest
    inbox, work = tmp_path / "in", tmp_path / "work"
    inbox.mkdir()
    (inbox / "A.PDF").write_bytes(b"x")
    calls = []
    monkeypatch.setattr(ingest, "ingest_pdf", lambda p, w, move=True, stem=None, case=None: calls.append((p, stem, case)) or [])
    monkeypatch.setattr(ingest, "_pdf_problem", lambda p: None)      # 中身は見本の1文字
    ingest.ingest_all(inbox, work)
    assert len(calls) == 1


def test_ingest_reads_subfolders(tmp_path, monkeypatch):
    """【1】に案件フォルダごと入れても取り込む。名前の頭に案件フォルダ名を付けて、同じ名前のPDFがぶつからない。"""
    from quote import ingest
    inbox, work = tmp_path / "in", tmp_path / "work"
    for d in ("RFQ1", "RFQ2"):
        (inbox / d).mkdir(parents=True)
        (inbox / d / "1.UTF-8'ja'AB12-CD3_01.pdf").write_bytes(b"x")
        (inbox / d / "Thumbs.db").write_bytes(b"x")
    (inbox / "top.pdf").write_bytes(b"x")
    calls = []
    monkeypatch.setattr(ingest, "ingest_pdf", lambda p, w, move=True, stem=None, case=None: calls.append((stem, case)) or [])
    monkeypatch.setattr(ingest, "_pdf_problem", lambda p: None)      # 中身は見本の1文字
    ingest.ingest_all(inbox, work)
    assert sorted(calls) == [("RFQ1_1.AB12-CD3_01", "RFQ1"), ("RFQ2_1.AB12-CD3_01", "RFQ2"), ("top", None)]
