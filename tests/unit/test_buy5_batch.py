"""【5】フォルダをまとめて読む(2026-12-23)。OCR は偽物"""
import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import buy5_batch as b5, buy_quotes as bq, read_profiles as rp  # noqa: E402


@pytest.fixture()
def env(tmp_path, monkeypatch):
    buy, db, mk = tmp_path / "buy", tmp_path / "db", tmp_path / "mk"
    for d in (buy, db, mk, buy / "取込済" / "見本", buy / "取込" / "202612"):
        d.mkdir(parents=True)
    for i, n in enumerate(["見本A-20240109141032033.pdf", "20261013115245382.pdf", "0978000000-20250609133846067.pdf", "前-20230101000000000.pdf"]):
        (buy / n).write_bytes(b"%PDF" + bytes([i]))
    (buy / "取込済" / "見本" / "済-20220202020202000.pdf").write_bytes(b"x")
    (buy / "取込" / "202612" / "入れた.pdf").write_bytes(b"y")
    (mk / "records.jsonl").write_text(json.dumps({"source_file": "前-20230101000000000.pdf", "unit_price": 5}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(bq, "BUY", buy); monkeypatch.setattr(bq, "MARKET", mk)
    monkeypatch.setattr(bq, "STORE", db / "q.jsonl"); monkeypatch.setattr(bq, "PROGRESS", db / "p.jsonl"); monkeypatch.setattr(bq, "SCOPE_EDIT", db / "s.json")
    monkeypatch.setattr(b5, "STATE", db / "st.json")
    monkeypatch.setattr(rp, "profile_for", lambda *a: None)
    monkeypatch.setattr(bq, "known_drawings", lambda: {"AB1": "f"})
    monkeypatch.setitem(bq._CACHE, "sig", None)
    b5._S.update(state="off", night=False, at=None, by="", retry_from="")
    b5._RUN.update(now=None, child=None, secs=[], loaded=False)
    b5._SCAN.update(at=0.0, v=None)
    bq.STORE.write_text(json.dumps({"id": "d", "by": "PDF・FAX(OCR)", "at": "2026-12-11T19:04:25", "sha": "z"}) + "\n" + json.dumps({"id": "d", "by": "人", "at": "2026-12-23T15:00:00"}) + "\n", encoding="utf-8")
    yield buy
    bq._CACHE["sig"] = None


def test_counts_and_dates(env):
    v = b5.scan(True)
    assert (v["total"], v["todo"], v["read"], v["none"], v["ng"]) == (5, 3, 2, 0, 0)
    assert v["oldest"] == "2022-02-02T02:02:02" and v["newest"] == "2026-10-13T11:52:45"
    assert v["drop"] == {"n": 1, "last": "2026-12-11T19:04:25"}                  # 人が直した時刻は数えない
    assert [n for n, _ in v["_todo"]][0].startswith("20261013")                  # 新しい資料から


def _run(n=1, night=False, quiet=True, others=False, calls=None):
    return [b5._step(lambda ps: (calls if calls is not None else []).append(ps), lambda: others, lambda: quiet) for _ in range(n)]


def test_reads_records_and_statuses(env, monkeypatch):
    ans = iter([{"ok": True, "rows": [{"drawing_no": "AB-1", "unit_price": 10, "page": 1}, {"drawing_no": "ZZ-9", "unit_price": 20, "page": 1}, {"unread": "x", "page": 2}]},
                {"ok": True, "rows": [{"unread": "x", "page": 1}]}, {"ok": False, "error": "壊れている"}, {"ok": True, "rows": []}])
    monkeypatch.setattr(b5, "_ask", lambda q: next(ans))
    monkeypatch.setattr(bq, "pages_for", lambda rows: [r["drawing_no"] for r in rows])
    calls = []
    _run(1, calls=calls)
    assert not bq.PROGRESS.exists()                                             # ボタンを押すまでは読まない
    b5.start("pc")
    _run(3, calls=calls)
    v = b5.scan(True)
    assert (v["todo"], v["read"], v["none"], v["ng"]) == (0, 3, 1, 1) and calls == [["AB-1"]]
    st = {r["drawing_no"]: r["status"] for r in bq.list_rows() if r.get("bulk") and not r.get("pre")}
    assert st == {"AB-1": "要確認", "ZZ-9": "図面なし"} and [r["drawing_no"] for r in bq.review_rows() if r.get("bulk")] == ["AB-1"]
    q = next(r for r in bq.all_quotes() if r.get("drawing_no") == "AB-1")
    assert bq.candidates("AB-1", 1)[0]["unsure"]                                  # 人が確かめるまで、自動では原価に使わない
    bq.edit_many([q["id"]], {"ignored": False})                                 # 「選んだ行を使う」
    assert not bq.candidates("AB-1", 1)[0]["unsure"] and {r["drawing_no"]: r["status"] for r in bq.list_rows() if r.get("bulk")}["AB-1"] == "一致"
    assert (env / "20261013115245382.pdf").exists()                              # 元の資料は動かさない
    assert not v["_todo"]
    b5._S["retry_from"] = "2999"                                                 # 人がもう一度押した時は、読めなかった物も読む
    assert len(b5.scan(True)["_todo"]) == 1


def test_pause_night_and_morning(env, monkeypatch):
    seen = []
    monkeypatch.setattr(b5, "_ask", lambda q: seen.append(q["name"]) or {"ok": True, "rows": []})
    monkeypatch.setattr(b5, "cpu", lambda *a: 10)
    hour = [15]

    class D(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 23, hour[0], 0, 0)
    monkeypatch.setattr(b5, "datetime", D)
    b5.start("pc"); _run(1); b5.pause("pc")
    _run(2)
    assert len(seen) == 1                                                        # 昼は再開しない
    hour[0] = 21
    _run(1, quiet=False)
    monkeypatch.setattr(b5, "cpu", lambda *a: 90)
    _run(1)
    assert b5._load()["state"] == "pause"                                        # だれか使っている・負荷が高い
    monkeypatch.setattr(b5, "cpu", lambda *a: 10)
    _run(1)
    assert len(seen) == 2 and b5._load()["night"]
    hour[0] = 7
    _run(1)
    assert b5._load()["state"] == "pause" and len(seen) == 2                     # 朝は止まる
    b5._S.update(state="off"); hour[0] = 21
    _run(1)
    assert b5._load()["state"] == "off"                                          # 一度も始めていない時は、夜も読まない


def test_interrupted_file_is_not_recorded(env, monkeypatch):
    monkeypatch.setattr(b5, "_ask", lambda q: None)
    b5.start("pc"); _run(1)
    assert not bq.PROGRESS.exists() and b5.scan(True)["todo"] == 3


def test_cpu_is_percent():
    assert 0 <= b5.cpu(0.2) <= 100


def test_unsure_quote_is_not_used_for_cost(monkeypatch):
    from quote.estimate import Estimator
    c = lambda **k: {"id": k.get("id", "x"), "unit_price": 1, "scope": {}, **k}   # noqa: E731
    e = Estimator()
    ans = [c(id="a", unsure=True)]
    monkeypatch.setattr(bq, "candidates", lambda *a: [dict(x) for x in ans])
    monkeypatch.setattr(bq, "pick_of", lambda i: None)
    f = lambda: e._buy_quote({"id": "p", "header": {}}, 1, {}, {"yen_per_piece": 5}, {"lines": []}, None)   # noqa: E731
    assert not f()["applied"] and f()["candidates"]
    ans.append(c(id="b", unit_price=100))
    assert f()["selected"]["id"] == "b"                                           # 確かめた物があれば、高くてもそちら
    monkeypatch.setattr(bq, "pick_of", lambda i: "a")
    assert f()["selected"]["id"] == "a"                                           # 人が選べば使う
