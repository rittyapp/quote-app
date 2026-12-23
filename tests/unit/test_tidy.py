"""解析AIの作業用の片付け(2026-12-23)"""
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import tidy  # noqa: E402

OLD = time.time() - 3 * 86400


@pytest.fixture()
def base(tmp_path, monkeypatch):
    monkeypatch.setattr(tidy, "WORK", tmp_path / "w")
    monkeypatch.setattr(tidy, "DONE", tmp_path / "d")
    monkeypatch.setattr(tidy, "CACHE", tmp_path / "c")
    monkeypatch.setitem(tidy._LAST, "at", "")

    def put(rel, old=True):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
        if old:
            os.utime(p, (OLD, OLD))
        return p

    def age():
        for d, _s, _f in os.walk(tmp_path, topdown=False):
            os.utime(d, (OLD, OLD))
    return tmp_path, put, age


def left(base):
    return sorted(p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file())


def test_only_used_up_files_go(base):
    b, put, age = base
    keep = ["d/a/a_p001.json", "d/a/a_p001.pdf", "d/a/_original/a.pdf", "d/a/_作業用/人のメモ.xlsx", "d/a/_作業用/sub/x.png",
            "d/b/b_p001.json", "d/b/_作業用/b_p001_facts.json", "w/b/b_p002.json", "w/b/_作業用/b_p002_facts.json",      # b は【2】で解析中
            "w/e/_original/e.pdf", "w/e/_作業用/e_p001_facts.json"]                                                     # 元のPDFがある
    gone = ["d/a/_作業用/a_p001_facts.json", "d/a/_作業用/title.png", "d/c/_作業用/crop.py", "w/f/_作業用/f_p001_facts.json"]
    for r in keep + gone + ["d/c/c_p001.json"]:
        put(r)
    (b / "w/g/_作業用").mkdir(parents=True)
    age()
    r = tidy.run()
    assert left(b) == sorted(keep + ["d/c/c_p001.json"])
    assert r == {"files": 4, "folders": 3}                                  # d/c/_作業用・w/f・w/g
    assert not (b / "w/f").exists() and not (b / "w/g").exists() and not (b / "d/c/_作業用").exists()


def test_new_files_wait_a_day(base):
    b, put, age = base
    put("d/a/a_p001.json"), put("d/a/_作業用/a_p001_facts.json", old=False), put("w/f/_作業用/f_p001_facts.json", old=False)
    age()
    assert tidy.run() == {"files": 0, "folders": 0} and len(left(b)) == 3
    (b / "w/n").mkdir()                                                    # いま作ったばかりのフォルダ(取り込みの途中かもしれない)
    tidy.run()
    assert (b / "w/n").exists()


def test_once_a_day_when_idle(base, monkeypatch):
    b, put, age = base
    n = []
    monkeypatch.setattr(tidy, "run", lambda idle: n.append(1) or {"files": 1, "folders": 0})
    ticks = iter(range(4))

    def sleep(_s):
        if next(ticks, None) is None:
            raise KeyboardInterrupt
    monkeypatch.setattr(tidy.time, "sleep", sleep)
    state = iter([False, True, True, True])
    with pytest.raises(KeyboardInterrupt):
        tidy.daily_loop(lambda: next(state))
    tidy._LAST["at"] = ""                                                  # 起動し直しても同じ日はしない
    assert len(n) == 1 and tidy._done_today()
