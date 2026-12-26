"""仕入先ごとのフォーマット(2026-12-26)。紙の内容は作り物"""
import copy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import buy_format as bf, buy_quotes as bq  # noqa: E402

X = {"no": 60, "dno": 140, "s1": 310, "s2": 365, "s3": 410, "spec": 480, "qty": 605, "unit": 625, "up": 700, "am": 815}
V = [0.045, 0.07, 0.465, 0.54, 0.615, 0.635, 0.725, 0.835]


def tok(t, x, y, w=None):
    w = w or max(8, len(t) * 7)
    return {"text": t, "x0": x - w / 2, "x1": x + w / 2, "y0": y - 6, "y1": y + 6, "cx": x, "cy": y, "score": 1.0}


def sheet(lines, total=None, dx=0, k=1.0):
    r = [tok("No.", 58, 330), tok("品", 225, 330), tok("名", 315, 330), tok("規格", 505, 330), tok("数量", 580, 330), tok("単", 663, 330), tok("価", 706, 330), tok("金", 764, 330), tok("額", 804, 330), tok("TEL 000-000-0000", 800, 150)]
    for i, (no, dno, a, b, c, sp, q, u, am) in enumerate(lines):
        y = 354 + i * 25
        for key, t in (("no", no), ("dno", dno), ("s1", a), ("s2", b), ("s3", c), ("spec", sp), ("qty", q), ("unit", "ケ"), ("up", u), ("am", am)):
            if t:
                r.append(tok(t, X[key], y, 150 if key == "dno" else None))
    r += [tok("合計", 680, 855), tok("材質:C3604", 100, 920)] + ([tok(total, 810, 855)] if total else [])
    for t in r:
        for key in ("x0", "x1", "cx"):
            t[key] = t[key] * k + dx
    return {"w": 1000, "h": 1000, "rows": r, "v": [x * k + dx / 1000 for x in V]}


L = [("1", "2700000001AB-315-10", "5.0x", "24x", "36", "Nis", "6", "150.00", "900"), ("2", "2700000001AB-315-31", "6.0x", "15x", "24", "Nis", "128", "80.00", "10,240"), ("3", "2700000001AB-315-32", "6.0φ", "x", "392", "Nis", "4", "610.00", "2,440")]


def fmt(**k):
    return bf.clean({**bf.draft(sheet(L)), "supplier": "見本めっき", **k})


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(bf, "FILE", tmp_path / "f.json")
    monkeypatch.setattr(bf, "WORK", tmp_path / "w")


def test_draft_and_read():
    f = fmt()
    assert [c["field"] for c in f["columns"]] == ["item_no", "drawing_no", "size", "name", "qty", "", "unit_price", "amount"]
    r = bf.read(sheet(L, "13,580"), f)
    assert [(x["drawing_no"], x["size"], x["name"], x["grade"], x["qty"], x["unit_price"], x["amount"]) for x in r["rows"]] == [
        ("2700000001AB-315-10", "5x24x36", "Nis", None, 6, 150, 900), ("2700000001AB-315-31", "6x15x24", "Nis", None, 128, 80, 10240), ("2700000001AB-315-32", "φ6x392", "Nis", None, 4, 610, 2440)]
    assert r["ok"] == 3 and r["total"] == 13580
    assert {x["grade"] for x in bf.read(sheet(L), {**f, "grade_note": True})["rows"]} == {"C3604"}
    assert bf.read(sheet([(*L[2][:2], "8.5", "x", "12", *L[2][5:])]), {**f, "round2": True, "fix": [["Nis", "ニッケル"]]})["rows"][0]["size"] == "φ8.5x12"
    assert bf.read(sheet(L), {**f, "fix": [["Nis", "ニッケル"]]})["rows"][0]["name"] == "ニッケル"


def test_shift_scale_and_upside_down():
    f = fmt()
    for o in (sheet(L, dx=12), sheet(L, dx=-8, k=1.02)):
        assert bf.read(o, f)["ok"] == 3
    o = sheet([(str(i + 1), f"27-{i:03d}-A", "5.0x", "24x", "36", "Nis", "2", "100.00", "200") for i in range(9)])
    o["rows"] = [{**t, "cy": t["cy"] - 100} for t in o["rows"]]
    for t in o["rows"]:
        t.update(x0=1000 - t["x1"], x1=1000 - t["x0"], cx=1000 - t["cx"], cy=1000 - t["cy"])
    assert bf.turn(o)["rot"] == 180 and bf.read(o, f)["ok"] == 9 and bf.turn(sheet(L))["rot"] == 0


def test_misreads():
    """行の No. がくっつく・金額の逆さ読み(006)・列をまたいで1つに読まれる"""
    f, o = fmt(), sheet(L, "13,580")
    for t in o["rows"]:
        if t["text"] == "900":
            t["text"] = "006"
        if t["text"] == "3":
            t["text"] = ""
        if t["text"].endswith("315-32"):
            t.update(text="3" + t["text"], x0=52)
    r = bf.read(o, f)
    assert r["rows"][2]["drawing_no"] == "2700000001AB-315-32" and r["ok"] == 3 and r["rows"][0]["amount"] == 900
    r = bf.read(sheet([(*L[0][:7], "150.00", "950")]), f)
    assert r["ok"] == 0 and "合わない" in r["rows"][0]["why"][0]
    o = {"w": 1000, "h": 1000, "rows": [tok("図番", 100, 300), tok("品名", 300, 300), tok("材質", 470, 300), tok("数量", 600, 300), tok("単価", 700, 300), tok("金額", 800, 300), tok("AB1-0804", 100, 330),
                                        tok("ガイドver3.11キャストナイロン青", 430, 330, 280), tok("2", 600, 330), tok("500", 700, 330), tok("1,000", 800, 330)], "v": [.05, .2, .41, .56, .65, .75, .9]}
    x = bf.read(o, bf.clean(bf.draft(o)))["rows"][0]
    assert (x["name"], x["grade"]) == ("ガイドver3.11", "キャストナイロン青")


def test_teach_from_corrected_rows():
    d = {"columns": [{"field": f, "x0": a, "x1": b} for f, a, b in (("item_no", .045, .07), ("name", .07, .25), ("size", .25, .465), ("grade", .465, .54), ("qty", .54, .615), ("", .615, .635), ("unit_price", .635, .725), ("amount", .725, .835))]}
    base = {**bf.draft(sheet(L)), **d}
    f = bf.teach(sheet(L), base, [{"unit_price": 80, "qty": 128, "fields": {"drawing_no": "2700000001AB-315-31", "name": "Nis", "grade": ""}}])
    assert [c["field"] for c in f["columns"]][1:4] == ["drawing_no", "size", "name"]


def test_save_pick_and_reread(monkeypatch, tmp_path):
    a = bf.save({**fmt(), "name": ""}, "人")
    bad = copy.deepcopy(fmt())
    bad["columns"] = [{"field": "unit_price", "x0": .725, "x1": .835}]
    b = bf.save({**bad, "name": "注文書"}, "人")
    assert len(bf.of("見本めっき")) == 2 and a["name"] == "フォーマット1" and bf.pick(sheet(L), "見本めっき")[0]["id"] == a["id"] and bf.pick(sheet(L), "ほかの会社") == (None, None)
    bf.delete(b["id"])
    assert len(bf.all_()) == 1
    with pytest.raises(ValueError):
        bf.clean({"columns": [{"field": "name", "x0": 0, "x1": .5}]})
    # 再取得: 人が直した欄は残す / 取りこぼした行は足す / 頼まれたら入れ替える
    (tmp_path / "b").mkdir()
    import fitz
    d = fitz.open()
    d.new_page()
    d.save(tmp_path / "b" / "1.pdf")
    monkeypatch.setattr(bq, "BUY", tmp_path / "b")
    monkeypatch.setattr(bf, "page", lambda rel, p: sheet(L))
    old = [{"id": "b5:x:1:1", "file": "1.pdf", "page": 1, "supplier": "見本めっき", "drawing_no": "T880-0036", "name": "手で直した", "grade": "C3604", "qty": 128, "unit_price": 80, "human_fields": ["name"], "origin": "buy5", "bulk": True},
           {"id": "b5:x:1:2", "file": "1.pdf", "page": 1, "supplier": "見本めっき", "drawing_no": "ちがう", "grade": "C3604", "qty": 4, "unit_price": 610, "origin": "buy5", "bulk": True}]
    monkeypatch.setattr(bq, "all_quotes", lambda: old)
    got = []
    monkeypatch.setattr(bq, "add_rows", lambda rows, by: got.append(rows) or rows)
    assert bf.one("1.pdf", False, "人", lambda p: 0) == 3
    r = {x["id"]: x for x in got[0]}
    assert "name" not in r["b5:x:1:1"] and r["b5:x:1:1"]["drawing_no"] == "2700000001AB-315-31" and r["b5:x:1:1"]["grade"] is None and r["b5:x:1:2"]["size"] == "φ6x392"
    n = next(x for k, x in r.items() if k not in ("b5:x:1:1", "b5:x:1:2"))
    assert n["qty"] == 6 and n["supplier"] == "見本めっき" and n["file"] == "1.pdf" and n["bulk"]
    bf.one("1.pdf", True, "人", lambda p: 0)
    r = {x["id"]: x for x in got[1]}
    assert r["b5:x:1:1"]["name"] == "Nis" and r["b5:x:1:1"]["human_fields"] == []


def test_ai_gets_masked_text(monkeypatch):
    from quote import agent_runner
    monkeypatch.setattr(bf, "page", lambda rel, p: sheet(L))
    monkeypatch.setattr(bf, "WORK", bq.DB / "buy_format_work_test")
    seen = {}
    monkeypatch.setattr(agent_runner, "run_task", lambda tag, msg, done, m: seen.update(done=done) or {"started": True})
    try:
        assert bf.ask_ai("1.pdf", 1, "見本めっき", [{"fields": {"name": "Nis"}}])["state"] == "run"
        d = next(bf.WORK.iterdir())
        t = (d / "依頼.md").read_text(encoding="utf-8")
        assert "10,240" not in t and "99,999" in t and "2700000001AB-315-10" in t and "Nis" in t
        seen["done"](0, "x", None)
        assert bf.ai_state("1.pdf", 1)["state"] == "ng"
        import json
        (d / "結果.json").write_text(json.dumps({"columns": bf.draft(sheet(L))["columns"], "multi": "one", "end": ["合計"]}), encoding="utf-8")
        seen["done"](0, "x", None)
        assert bf.ai_state("1.pdf", 1)["state"] == "ok" and bf.ai_state("1.pdf", 1)["fmt"]["columns"]
    finally:
        import shutil
        shutil.rmtree(bf.WORK, ignore_errors=True)
