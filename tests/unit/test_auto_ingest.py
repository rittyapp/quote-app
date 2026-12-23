"""【1】に直接入れたファイルの自動の取り込み(2026-12-23)"""
import sys
from pathlib import Path

import fitz
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import agent_runner, auto_ingest as ai, ingest  # noqa: E402


def _pdf(p, text="A"):
    p.parent.mkdir(parents=True, exist_ok=True)
    d = fitz.open()
    d.new_page().insert_text((50, 50), text)
    d.save(p)
    return p


@pytest.fixture()
def box(tmp_path, monkeypatch):
    ai._S.update(seen={}, left={}, wait=0)
    monkeypatch.setattr(ingest, "DONE_SRC", tmp_path / "src")
    monkeypatch.setattr("quote.reuse.apply", lambda *a, **k: None)
    inbox, work, calls = tmp_path / "in", tmp_path / "w", []
    inbox.mkdir()

    def go(skip):
        calls.append(sorted(p.name for p in skip))
        return {"pages": len(ingest.ingest_all(inbox, work, skip=skip))}
    return inbox, work, calls, lambda: ai.tick(go, inbox)


def test_waits_until_copy_is_finished(box):
    inbox, work, calls, tick = box
    assert tick() is None and not calls                          # 空なら何もしない
    _pdf(inbox / "案件/a.pdf", "a")
    assert tick() is None                                        # 見つけた回は待つ
    _pdf(inbox / "案件/b.pdf", "b")
    assert tick() is None                                        # まだ増えている
    r = tick()
    assert r["pages"] == 2 and len(calls) == 1 and not (inbox / "案件").exists()
    assert tick() is None and tick() is None and len(calls) == 1


def test_half_written_file_is_not_taken(box):
    inbox, work, calls, tick = box
    (inbox / "big.pdf").write_bytes(b"%PDF-1.7" + b"\0" * 5000)    # 大きさだけ先に取ったコピーの途中
    for _ in range(4):
        assert tick() is None
    assert not calls and (inbox / "big.pdf").exists()
    _pdf(inbox / "big.pdf")
    tick()
    assert tick()["pages"] == 1


def test_broken_pdf_stays_and_is_told_once(box, capsys):
    inbox, work, calls, tick = box
    (inbox / "壊れ.pdf").write_bytes(b"%PDF-1.7 this is not a pdf")
    _pdf(inbox / "ok.pdf")
    tick()
    assert tick()["pages"] == 1
    assert capsys.readouterr().out.count("壊れ.pdf") == 1 and (inbox / "壊れ.pdf").exists() and not list(work.glob("壊れ*"))
    for _ in range(3):
        tick()
    _pdf(inbox / "next.pdf", "n")
    tick()
    assert tick()["pages"] == 1 and calls[-1] == ["壊れ.pdf"] and "壊れ.pdf" not in capsys.readouterr().out   # 前に取り込めなかった物は飛ばす
    _pdf(inbox / "壊れ.pdf", "z")                                 # 入れ直したら取り込む
    tick()
    assert tick()["pages"] == 1


def test_file_in_use_does_not_block_others_forever(box, monkeypatch):
    inbox, work, calls, tick = box
    _pdf(inbox / "open.pdf", "o"), _pdf(inbox / "x.pdf", "x")
    ok = ai._ready
    monkeypatch.setattr(ai, "_ready", lambda p: p.name != "open.pdf" and ok(p))
    n = 0
    while not calls:
        tick()
        n += 1
    assert n == 1 + ai.WAIT_TICKS and calls == [["open.pdf"]] and (inbox / "open.pdf").exists()
    monkeypatch.setattr(ai, "_ready", ok)                        # 閉じたら取り込む
    assert tick()["pages"] == 1


def test_stopped_by_user():
    assert agent_runner.stopped_by_user({"stopped": "ボタンで停止(10:00)"})
    assert not agent_runner.stopped_by_user({"stopped": "【2】に読み取り待ちが無いため自動で停止"}) and not agent_runner.stopped_by_user(None)
