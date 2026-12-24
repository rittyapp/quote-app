"""フォルダの監視(重複しないコピー)と CSV出力(2026-12-24)"""
import csv
import io
import os
import sys
import time
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import buy5_batch as b5, buy_csv, buy_quotes as bq, buy_watch as bw  # noqa: E402

OLD = time.time() - 3600


def pdf(p, body, t=OLD):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"%PDF-1\n" + body + b"\n%%EOF")
    os.utime(p, (t, t))


@pytest.fixture()
def env(tmp_path, monkeypatch):
    buy, src, db = tmp_path / "base" / "buy", tmp_path / "fax", tmp_path / "db"
    for d in (buy, src, db):
        d.mkdir(parents=True)
    monkeypatch.setattr(bq, "BUY", buy)
    monkeypatch.setattr(bq, "STORE", db / "q"); monkeypatch.setattr(bq, "PROGRESS", db / "p"); monkeypatch.setattr(b5, "STATE", db / "st")
    monkeypatch.setattr(bw, "CONF", db / "w.json"); monkeypatch.setattr(bw, "SEEN", db / "w.jsonl")
    bw._S.update(seen=None, fail={})
    b5._RUN["loaded"] = False
    b5._SCAN.update(at=0.0, full=0.0, v=None)
    b5._S.update(state="off", night=False, at=None, by="", retry_from="")
    bw._save({"on": True, "folder": str(src), "sub": True, "since": "", "last": None})      # 前の版の設定(1つだけ)も読める
    yield src, buy
    b5._SCAN.update(at=0.0, full=0.0, v=None)


def names(d):
    return sorted(p.name for p in d.glob("*") if p.is_file())


def test_copies_only_new(env):
    src, buy = env
    pdf(buy / "a.pdf", b"AAA"); pdf(buy / "取込済" / "x" / "moved.pdf", b"MMM")
    pdf(src / "a.pdf", b"AAA"); pdf(src / "b.pdf", b"BBB"); pdf(src / "sub" / "c.pdf", b"CCCC"); pdf(src / "renamed.pdf", b"MMM")      # renamed = 取込済 と同じ中身
    pdf(src / "b copy.pdf", b"BBB"); pdf(src / "now.pdf", b"N", time.time()); (src / "half.pdf").write_bytes(b"%PDF-1 xx"); os.utime(src / "half.pdf", (OLD, OLD)); (src / "memo.txt").write_text("x")
    r = bw.run_once(bw.conf()["folders"][0])
    assert names(buy) == ["a.pdf", "b.pdf", "c.pdf"] or names(buy) == ["a.pdf", "b copy.pdf", "c.pdf"]
    assert (r["new"], r["same"], r["wait"]) == (2, 3, 2) and len(names(src)) == 7                       # 元は変えない
    assert abs((buy / "c.pdf").stat().st_mtime - OLD) < 2
    (buy / "c.pdf").unlink()
    bw._S["seen"] = None                                                                              # 起動し直しても
    assert bw.run_once(bw.conf()["folders"][0])["new"] == 0 and "c.pdf" not in names(buy)                                    # 【5】から消した物は、もう入らない
    pdf(src / "a.pdf", b"AAA-2", OLD + 5)
    assert bw.run_once(bw.conf()["folders"][0])["new"] == 1 and "a_2.pdf" in names(buy)                                       # 同じ名前で中身が違う


def test_since_and_bad_folder(env, tmp_path):
    src, buy = env
    pdf(src / "x-20240101000000000.pdf", b"1"); pdf(src / "x-20261201000000000.pdf", b"22")
    bw.set_conf({"folders": [{"folder": str(src), "since": "2026-01-01"}]})
    assert bw.run_once(bw.conf()["folders"][0])["old"] == 1 and names(buy) == ["x-20261201000000000.pdf"]
    bw.set_conf({"folders": [{"folder": str(src)}]})
    assert bw.run_once(bw.conf()["folders"][0])["new"] == 1
    for bad in ("", str(tmp_path / "none"), str(buy), str(buy.parent), str(buy / "取込")):
        with pytest.raises(ValueError):
            bw.set_conf({"on": True, "folders": [{"folder": bad}]})


def test_reads_soon_but_respects_pause(env, monkeypatch):
    from quote import buy_draw
    src, buy = env
    monkeypatch.setattr(buy_draw, "wake", lambda: None)
    pdf(src / "n.pdf", b"9")
    b5._set(state="pause", by="pc")
    bw.tick()
    assert b5._load()["state"] == "pause" and bw.conf()["last"]["folders"][0]["new"] == 1                            # 人が中断した時は、そのまま
    b5._set(state="pause", by="朝になったので自動で中断")
    pdf(src / "m.pdf", b"88")
    bw.tick()
    assert b5._load()["state"] == "run"


def test_many_folders(env, tmp_path, monkeypatch):
    from quote import buy_draw
    src, buy = env
    monkeypatch.setattr(buy_draw, "wake", lambda: None)
    b, c = tmp_path / "scan", tmp_path / "gone"
    pdf(src / "a.pdf", b"A"); pdf(b / "b.pdf", b"BB"); pdf(b / "a2.pdf", b"A"); c.mkdir()
    v = bw.set_conf({"on": True, "folders": [{"folder": str(src)}, {"folder": str(c)}, {"folder": str(b)}, {"folder": str(b) + "/"}, {"folder": " "}]})
    assert [f["folder"] for f in v["folders"]] == [str(src), str(c), str(b)]                          # 同じフォルダ・空の行は入らない
    c.rmdir()
    bw.tick()
    r = bw.conf()["last"]["folders"]
    assert (r[0]["new"], r[2]["new"], r[2]["same"]) == (1, 1, 1) and "開けません" in r[1]["error"] and names(buy) == ["a.pdf", "b.pdf"]      # 1つが開けなくても続ける


def test_csv(monkeypatch):
    rows = [{"id": "1", "supplier": "ア/イ", "drawing_no": "AB-1", "name": "=1+1", "qty": 2, "unit_price": 50, "status": "一致", "folder": "F", "file": "x-20260102030405000.pdf", "file_label": "x", "page": 1},
            {"id": "2", "supplier": "ウ", "drawing_no": "", "qty": 1, "unit_price": 5, "status": "図面なし", "file": "y.pdf"}, {"id": "3", "supplier": "ウ", "status": "一致", "file": "z.pdf"}]
    monkeypatch.setattr(bq, "view", lambda: {"rows": rows}); monkeypatch.setattr(buy_csv, "customers", lambda: {"F": "客A"})
    n, d = buy_csv.export(["1"], "supplier")
    assert n.startswith("ア_イ_") and d.startswith(b"\xef\xbb\xbf") and b"\r\n" in d
    r = list(csv.DictReader(io.StringIO(d.decode("utf-8-sig"))))[0]
    assert (r["客先"], r["金額"], r["品名"], r["受信日時"]) == ("客A", "100", "'=1+1", "2026/01/02 03:04:05")
    n, d = buy_csv.export(["1", "2", "3"], "customer")
    z = zipfile.ZipFile(io.BytesIO(d))
    assert n.endswith(".zip") and {x.split("_")[0] for x in z.namelist()} == {"客A", "客先不明"} and all(i.flag_bits & 0x800 for i in z.infolist())
    with pytest.raises(ValueError):
        buy_csv.export([], "supplier")
