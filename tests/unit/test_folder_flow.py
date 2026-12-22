import json
from quote import store


def _page(d, folder, n, status):
    (d / folder).mkdir(parents=True, exist_ok=True)
    p = d / folder / f"{folder}_p{n:03d}.json"
    p.write_text(json.dumps({"id": p.stem, "extraction": {"status": status}, "material": {"grade": "S45C"}}), encoding="utf-8")
    return p


def test_move_and_return(tmp_path, monkeypatch):
    work, done = tmp_path / "w", tmp_path / "d"
    work.mkdir(); done.mkdir()
    monkeypatch.setattr(store, "WORK", work); monkeypatch.setattr(store, "DONE", done)
    _page(work, "A", 1, "DONE"); _page(work, "A", 2, "DONE")
    _page(work, "B", 1, "DONE"); _page(work, "B", 2, "TODO")
    _page(work, "C", 1, "DONE")
    (work / "B" / "B_p001.png").write_bytes(b"x")
    assert store.move_done_folders({"A", "B"}) == ["A", "B"]     # B は済んだページだけ移る、C は今回の対象外
    assert (done / "A" / "A_p001.json").exists() and not (work / "A").exists()
    assert (done / "B" / "B_p001.json").exists() and (done / "B" / "B_p001.png").exists() and (work / "B" / "B_p002.json").exists()
    assert (work / "C").exists()
    assert len(list(store.iter_json("all"))) == 5
    back = store.reset_returned_folders()                          # C は【3】から戻された扱い
    assert back == ["C_p001"]
    rec = json.loads((work / "C" / "C_p001.json").read_text(encoding="utf-8"))
    assert rec["extraction"]["status"] == "TODO" and rec["material"]["grade"] == "S45C"
    assert rec["extraction"]["reanalyze"]["from_status"] == "DONE"


def test_priority_order(tmp_path, monkeypatch):
    work, done = tmp_path / "w", tmp_path / "d"
    work.mkdir(); done.mkdir()
    monkeypatch.setattr(store, "WORK", work); monkeypatch.setattr(store, "DONE", done)
    monkeypatch.setattr(store, "PRIORITY_FILE", tmp_path / "q.txt")
    for f, at in (("X", "2026-10-20T10:00:00"), ("Y", "2026-10-19T10:00:00"), ("Z", "2026-10-21T10:00:00")):
        p = _page(work, f, 1, "TODO")
        r = json.loads(p.read_text(encoding="utf-8")); r["provenance"] = {"processed_at": at}; p.write_text(json.dumps(r), encoding="utf-8")
    assert store.todo_pages() == ["Y_p001", "X_p001", "Z_p001"]   # 古い順
    assert store.set_priority(["Z_p001"]) == 1
    assert store.todo_pages() == ["Z_p001", "Y_p001", "X_p001"]
    assert (tmp_path / "q.txt").read_text(encoding="utf-8").split() == ["Z_p001"]
    store.set_priority(["Z_p001"], on=False)
    assert store.todo_pages()[0] == "Y_p001"


def test_sweep(tmp_path, monkeypatch):
    import os, time
    work, done = tmp_path / "w", tmp_path / "d"
    work.mkdir(); done.mkdir()
    monkeypatch.setattr(store, "WORK", work); monkeypatch.setattr(store, "DONE", done)
    monkeypatch.setattr(store, "_SWEEP_FILE", tmp_path / "seen.json")
    monkeypatch.setattr(store, "note_ai_finished", lambda paths: None)
    monkeypatch.setattr(store, "INDEX_FILE", tmp_path / "idx.tsv")
    old = time.time() - 120
    a1 = _page(work, "A", 1, "DONE"); os.utime(a1, (old, old))          # 初回: 今ある解析済みは【3】へ
    _page(work, "B", 1, "TODO")
    assert store.sweep()["moved"] == ["A_p001"] and (done / "A" / "A_p001.json").exists()
    b = work / "B" / "B_p001.json"                                          # AI が書き終えた
    r = json.loads(b.read_text(encoding="utf-8")); r["extraction"]["status"] = "DONE"; b.write_text(json.dumps(r), encoding="utf-8")
    assert store.sweep()["moved"] == []                                     # 書いた直後は待つ
    os.utime(b, (old, old))
    assert store.sweep()["moved"] == ["B_p001"] and not (work / "B").exists()
    import shutil; shutil.move(str(done / "A"), work / "A")                 # ユーザーが【3】→【2】へ戻した
    out = store.sweep()
    assert out == {"moved": [], "back": ["A_p001"]}
    assert json.loads((work / "A" / "A_p001.json").read_text(encoding="utf-8"))["extraction"]["status"] == "TODO"

    idx = (tmp_path / "idx.tsv").read_text(encoding="utf-8").splitlines()
    assert idx[0].startswith("客先\t図番") and any("【3】" in l or "d/" in l or "B_p001" in l for l in idx[1:])
    assert store.same_case_done("A_p002") == []


def test_request_reanalyze(tmp_path, monkeypatch):
    work, done = tmp_path / "w", tmp_path / "d"
    work.mkdir(); done.mkdir()
    monkeypatch.setattr(store, "WORK", work); monkeypatch.setattr(store, "DONE", done)
    monkeypatch.setattr(store, "_SWEEP_FILE", tmp_path / "seen.json"); monkeypatch.setattr(store, "PRIORITY_FILE", tmp_path / "q.txt")
    p = _page(done, "Z", 1, "DONE")
    r = json.loads(p.read_text(encoding="utf-8"))
    r["fact_edits"] = [{"at": "2026-10-01T10:00:00", "field": "grade", "new": "SUS304", "note": "材質は304"}]
    r["adjust"] = {"decided": {"cost": 800}}
    p.write_text(json.dumps(r), encoding="utf-8"); (done / "Z" / "Z_p001.png").write_bytes(b"x")
    import pytest
    with pytest.raises(ValueError):
        store.request_reanalyze("Z_p001", "  ")
    out = store.request_reanalyze("Z_p001", "穴はM6タップ4か所")
    q = json.loads((work / "Z" / "Z_p001.json").read_text(encoding="utf-8"))
    assert (work / "Z" / "Z_p001.png").exists() and not (done / "Z" / "Z_p001.json").exists()
    assert q["extraction"]["status"] == "TODO" and q["extraction"]["reanalyze"]["comment"] == "穴はM6タップ4か所"
    assert q["extraction"]["reanalyze"]["memos"][0]["text"] == "材質は304" and q["extraction"]["priority"]
    assert q["adjust"]["decided"] == {"cost": 800} and q["material"]["grade"] == "S45C"   # 人の値・読み取りは残す
    assert "header" in out["filled"] and "id" not in out["filled"]                          # 古いJSONに足りない項目だけ足す
    assert store.sweep()["back"] == []                                                        # 見回りで「戻された」と二重に扱わない


def test_bulk_edit(tmp_path, monkeypatch):
    work, done = tmp_path / "w", tmp_path / "d"
    work.mkdir(); done.mkdir()
    monkeypatch.setattr(store, "WORK", work); monkeypatch.setattr(store, "DONE", done)
    monkeypatch.setattr(store, "_SWEEP_FILE", tmp_path / "seen.json"); monkeypatch.setattr(store, "PRIORITY_FILE", tmp_path / "q.txt")

    class E:
        def apply(self, rec):
            return rec
    _page(work, "T", 1, "TODO"); _page(done, "D", 1, "DONE")
    r = store.bulk_edit(["T_p001", "D_p001"], {"customer": "客先P", "category": "RFQ1"}, "SKIP", est=E())
    assert r["done"] == ["T_p001", "D_p001"] and not r["errors"]
    t = json.loads((work / "T" / "T_p001.json").read_text(encoding="utf-8"))
    assert t["header"]["customer"] == "客先P" and t["category"] == "RFQ1"
    assert t["extraction"]["status"] == "SKIP" and t["quote_target"] is False and any(e["new"] == "SKIP" for e in t["fact_edits"])
    r = store.bulk_edit(["D_p001"], {}, "TODO", est=E())                        # OK/SKIP → TODO = 再解析
    d = json.loads((work / "D" / "D_p001.json").read_text(encoding="utf-8"))
    assert r["reanalyze"] == ["D_p001"] and d["extraction"]["status"] == "TODO" and d["quote_target"] is not False
    assert "一括" in d["extraction"]["reanalyze"]["comment"]


def test_human_values_survive_ai(tmp_path, monkeypatch):
    """解析前に人が入れた値: TODO のまま。AIが違う値を書いても人の値に戻り、AIの値は ai_conflicts に。解析反映で採れる"""
    from quote import facts
    work, done = tmp_path / "w", tmp_path / "d"
    work.mkdir(); done.mkdir()
    monkeypatch.setattr(store, "WORK", work); monkeypatch.setattr(store, "DONE", done)
    monkeypatch.setattr(store, "_SWEEP_FILE", tmp_path / "seen.json"); monkeypatch.setattr(store, "INDEX_FILE", tmp_path / "i.tsv")
    monkeypatch.setattr(store, "note_ai_finished", lambda paths: None)
    p = _page(work, "H", 1, "TODO")
    rec = json.loads(p.read_text(encoding="utf-8"))
    ch = facts.apply_patch(rec, {"drawing_no": "AB-1", "quantity": "3"})
    store.record_human(rec["id"], ch)
    assert rec["extraction"]["status"] == "TODO" and ch[0]["phase"] == "before_ai"       # 解析前の入力でも TODO のまま
    p.write_text(json.dumps(rec), encoding="utf-8")
    store.sweep()
    ai = json.loads(p.read_text(encoding="utf-8"))                                        # AIがファイルを書き直した(人の訂正の記録ごと消えた)
    ai.pop("fact_edits", None)
    ai["header"] = {"drawing_no": "AB-7", "quantity": 3}; ai["extraction"]["status"] = "DONE"
    p.write_text(json.dumps(ai), encoding="utf-8")
    store.sweep()                                                                         # 書いた直後(60秒以内)は移さないが、人の値は戻す
    got = json.loads(p.read_text(encoding="utf-8"))
    assert got["header"]["drawing_no"] == "AB-1" and got["ai_conflicts"]["drawing_no"]["ai"] == "AB-7"
    assert "quantity" not in got["ai_conflicts"]                                          # 同じ値なら不一致にしない
    assert [e["phase"] for e in got["fact_edits"]] == ["before_ai", "before_ai"]          # 消された訂正の履歴も記録から戻る
    r = store.adopt_ai("H_p001")                                                           # 一括解析反映
    got = json.loads(p.read_text(encoding="utf-8"))
    assert got["header"]["drawing_no"] == "AB-7" and "ai_conflicts" not in got
    assert store.human_values("H_p001")["drawing_no"]["value"] == "AB-7"                   # 採った値が新しい人の値になる


def test_list_follows_moved_page(tmp_path, monkeypatch):
    """一覧が【2】を読む直前に見回りが【3】へ移しても、移った先から読む(一覧から消えない・重複しない)"""
    work, done = tmp_path / "w", tmp_path / "d"
    work.mkdir(); done.mkdir()
    monkeypatch.setattr(store, "WORK", work); monkeypatch.setattr(store, "DONE", done)
    p = _page(work, "M", 1, "DONE")
    paths = [p]                                      # 一覧が先にファイルの場所を集めた
    import shutil
    (done / "M").mkdir(); shutil.move(str(p), done / "M" / p.name)    # その直後に見回りが【3】へ移した
    got = store.load_many(paths + [done / "M" / p.name], follow=True)
    assert [x[0] for x in got] == [done / "M" / p.name]
    assert store.load_many(paths) == []              # 見回り側は黙って飛ばす
