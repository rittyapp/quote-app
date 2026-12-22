"""この図面をロック・見積書の出力で自動ロック(2026-12-22)"""
import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import price_lock as pl, pricing_edit as pe, store  # noqa: E402
from quote.estimate import Estimator  # noqa: E402

GOLD = Path(__file__).resolve().parents[1] / "golden" / "AB010.json"


@pytest.fixture
def rec(tmp_path, monkeypatch):
    monkeypatch.setattr(pl, "DIR", tmp_path / "price_locks")
    return Estimator().apply(json.loads(GOLD.read_text(encoding="utf-8")))


def dearer():
    """全体の値(チャージ・粗利率・時間)を全部変えた設定"""
    e = Estimator()
    e.rules = copy.deepcopy(e.rules)
    e.rules["charge_rates"] = {k: v * 3 for k, v in e.rules["charge_rates"].items()}
    e.rules["rule_version"] = "test-next"
    e.corr = {**(e.corr or {}), "margin_rate": 0.6, "global": 2.0}
    return e


def test_locked_price_never_moves(rec):
    old = rec["estimate"]["unit_price"]
    assert dearer().apply(copy.deepcopy(rec))["estimate"]["unit_price"] > old
    assert pl.lock(Estimator(), rec) and not pl.lock(Estimator(), rec)
    rec = json.loads(json.dumps(rec, ensure_ascii=False))
    assert dearer().apply(rec)["estimate"]["unit_price"] == old
    v = pe.view(dearer(), rec)
    assert v["estimate"]["unit_price"] == old
    assert pe.view(dearer(), rec, pe.clean_adjust({"drawing_factor": 1}))["estimate"]["unit_price"] == old
    assert pl.frozen(rec)
    assert pl.unlock(rec) and dearer().apply(rec)["estimate"]["unit_price"] > old


def test_own_edit_uses_locked_globals(rec):
    base = copy.deepcopy(rec)
    pl.lock(Estimator(), rec)
    for r in (rec, base):
        r["header"]["quantity"] = 7
    want = Estimator().apply(base)["estimate"]["unit_price"]
    got = dearer().apply(rec)["estimate"]
    assert got["qty"] == 7 and got["unit_price"] == want
    assert pl.frozen(rec)                                     # 直した後の値で、また留まる


def test_old_lock_is_upgraded_and_pins_removed(rec):
    vk = next(i["vkey"] for i in rec["estimate"]["machining"]["items"] if i.get("vkey"))
    rec["adjust"] = {"unit_minutes": {vk: 5, "人が決めた": 2}, "unit_lock": {"at": "2026-12-21T10:00:00", "keys": [vk]}}
    Estimator().apply(rec)
    assert pl.frozen(rec) and rec["adjust"]["unit_lock"]["at"] == "2026-12-21T10:00:00"
    pl.unlock(rec)
    assert rec["adjust"] == {"unit_minutes": {"人が決めた": 2}}


def test_quote_output_locks(rec, tmp_path, monkeypatch):
    p = tmp_path / "x.json"
    p.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(store, "find", lambda i: p if i == "x" else None)
    mt = p.stat().st_mtime_ns
    assert pl.lock_quoted(Estimator(), [{"quote_no": "Q-1", "ids": ["x", "無い"]}]) == ["無い"]
    r = json.loads(p.read_text(encoding="utf-8"))
    assert r["adjust"]["unit_lock"]["quote_no"] == "Q-1" and pl.frozen(r) and p.stat().st_mtime_ns == mt
    assert r["estimate"] == json.loads(json.dumps(rec["estimate"]))
    monkeypatch.setattr(store, "iter_json", lambda *_a: [p])
    monkeypatch.setattr(store, "load_many", lambda *_a, **_k: [(p, store.load(p))])
    from quote import archive
    monkeypatch.setattr(archive, "recalc", lambda *a, **k: 0)
    assert store.maintain(dearer())["recalculated"] == 0
