"""サーバーの番号と、フォルダの統合(2026-12-23 ユーザー指示)"""
import json
import re
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import ingest, page_index, server_id, store  # noqa: E402


def _pdf(p, texts):
    import fitz
    d = fitz.open()
    for t in texts:
        d.new_page().insert_text((50, 50), t)
    p.parent.mkdir(parents=True, exist_ok=True)
    d.save(p)
    return p


@pytest.fixture()
def as_server(monkeypatch):
    monkeypatch.setattr(page_index, "touch", lambda *a: None)

    def go(s):
        monkeypatch.setattr(server_id, "sid", lambda: s)
    return go


def test_sid_is_stable_4_hex():
    assert re.fullmatch(r"[0-9A-F]{4}", server_id.sid()) and server_id.sid() == server_id.sid()


def test_merge_two_servers(tmp_path, as_server):
    """同じ名前・違う図面を2台で取り込み、フォルダを雑にまとめる → 両方残り、混ざらない"""
    for s, tx in (("AAAA", ["A1", "A2", "A3"]), ("BBBB", ["B1"])):
        as_server(s)
        ingest.ingest_pdf(_pdf(tmp_path / f"in{s}" / "zumen.pdf", tx), tmp_path / s)
    shutil.copytree(tmp_path / "BBBB", tmp_path / "AAAA", dirs_exist_ok=True)
    js = sorted((tmp_path / "AAAA").glob("*/*_p*.json"))
    assert [j.stem for j in js] == ["zumen_AAAA_p001", "zumen_AAAA_p002", "zumen_AAAA_p003", "zumen_BBBB_p001"]
    assert [j.with_suffix(".txt").read_text(encoding="utf-8").strip() for j in js] == ["A1", "A2", "A3", "B1"]
    recs = [json.loads(j.read_text(encoding="utf-8")) for j in js]
    assert all(r["id"] == j.stem == j.parent.name + j.stem[-5:] for r, j in zip(recs, js))
    assert len({store._same_key(r, j) for r, j in zip(recs, js)}) == 4


def test_same_pdf_on_two_servers_has_same_key(tmp_path, as_server):
    src = _pdf(tmp_path / "x" / "zumen.pdf", ["same"])
    ks = set()
    for s in ("AAAA", "BBBB"):
        as_server(s)
        j = ingest.ingest_pdf(src, tmp_path / s, move=False)[0]
        ks.add(store._same_key(json.loads(j.read_text(encoding="utf-8")), j))
    old = json.loads(j.read_text(encoding="utf-8"))
    old["provenance"].pop("base_name")                       # 番号を付ける前の版で取り込んだ物
    ks.add(store._same_key(old, tmp_path / "zumen" / "zumen_p001.json"))
    assert len(ks) == 1


def test_same_name_new_content_is_another_drawing(tmp_path, as_server):
    """同じ名前で中身の違う PDF: 前は、画像だけ新しくなって解析結果が古いままだった"""
    as_server("AAAA")
    w = tmp_path / "w"
    a = ingest.ingest_pdf(_pdf(tmp_path / "i" / "z.pdf", ["OLD"]), w)[0]
    b = ingest.ingest_pdf(_pdf(tmp_path / "i" / "z.pdf", ["NEW"]), w)[0]
    c = ingest.ingest_pdf(_pdf(tmp_path / "i" / "z.pdf", ["NEW2"]), w)[0]
    assert [x.stem for x in (a, b, c)] == ["z_AAAA_p001", "z_AAAA_2_p001", "z_AAAA_3_p001"]
    assert a.with_suffix(".txt").read_text(encoding="utf-8").strip() == "OLD" and store.find is not None


def test_done_and_old_names(tmp_path, as_server, monkeypatch):
    from quote import paths
    as_server("AAAA")
    w, d = tmp_path / "w", tmp_path / "d"
    monkeypatch.setattr(ingest, "WORK", w)
    for k in ("DONE", "ARCHIVE", "TRASH"):
        monkeypatch.setattr(paths, k, d if k == "DONE" else tmp_path / k)
    a = ingest.ingest_pdf(_pdf(tmp_path / "i" / "z.pdf", ["OLD"]), w)[0]
    shutil.move(str(a.parent), d / a.parent.name) if d.mkdir() is None else None
    assert ingest.ingest_pdf(_pdf(tmp_path / "i" / "z.pdf", ["NEW"]), w)[0].stem == "z_AAAA_2_p001"      # 【3】にある物とも比べる
    # 番号を付ける前の名前で【2】にある同じ PDF は、二重に取り込まない
    src = _pdf(tmp_path / "i" / "y.pdf", ["Y"])
    j = ingest.ingest_pdf(src, w, move=False)[0]
    o = w / "y"
    shutil.copytree(j.parent, o)
    for f in list(o.glob("y_AAAA_p*")):
        f.rename(o / f.name.replace("_AAAA", ""))
    shutil.rmtree(j.parent)
    assert [x.parent.name for x in ingest.ingest_pdf(src, w, move=False)] == ["y"]


def test_same_file_sent_twice_is_registered_once(tmp_path, as_server, monkeypatch, capsys):
    """続けて2回送られた同じ図面: 2つ目は登録しない・【1】に残さない。別の日にもう一度来た時は、前の結果を上書きしない別の図面にする"""
    from quote import paths
    as_server("AAAA")
    i, w, d = tmp_path / "i", tmp_path / "w", tmp_path / "d"
    d.mkdir()
    monkeypatch.setattr(ingest, "WORK", w)
    monkeypatch.setattr(ingest, "DONE_SRC", tmp_path / "src")
    for k in ("DONE", "ARCHIVE", "TRASH"):
        monkeypatch.setattr(paths, k, d if k == "DONE" else tmp_path / k)
    monkeypatch.setattr(store, "WORK", w); monkeypatch.setattr(store, "DONE", d)
    src = _pdf(tmp_path / "x" / "z.pdf", ["SAME"])

    def send():
        i.mkdir(exist_ok=True)
        shutil.copy2(src, i / "z.pdf")
        return ingest.ingest_pdf(i / "z.pdf", w)
    a = send()[0]
    assert send() == [] and not (i / "z.pdf").exists() and (tmp_path / "src").exists()       # 【2】にある
    shutil.move(str(a.parent), d / a.parent.name)
    assert send() == [] and "前に入れた図面なので" in capsys.readouterr().out                          # 【3】へ移った後(同じ日)
    j = d / a.parent.name / a.name
    r = json.loads(j.read_text(encoding="utf-8"))
    r["provenance"]["input_at"] = r["provenance"]["processed_at"] = r["extraction"]["at"] = "2026-01-05T10:00:00"
    r["extraction"]["status"] = "DONE"
    monkeypatch.setattr(store, "_SEEN", {}); monkeypatch.setattr(store, "_save_seen", lambda p: None); monkeypatch.setattr(store, "_ai_time", lambda *a: "2026-01-05T10:00:00")
    j.write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
    assert send()[0].stem == "z_AAAA_2_p001"
    r["reuse"] = {"from": r["id"], "dup": True, "price": "前回の単価"}
    r["adjust"] = {"override_unit_price": 900, "note": "前回と同じ図面(z 2026-12-24)の単価 900 円を流用"}
    from quote.reuse import release_price
    assert store.summary(r, j)["reuse"] is None and release_price(r) and not r["reuse"] and r["adjust"]["override_unit_price"] is None
