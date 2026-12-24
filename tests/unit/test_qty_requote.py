"""数量を変えた時の、白銅・シンクスの取り直し(2026-12-24)"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import hakudo_auto as ha, material_quote as mq, multi, qty_requote as qr, shinx_auto as sa  # noqa: E402
from quote.estimate import Estimator, material_quote_options  # noqa: E402
from quote.hakudo_web import key  # noqa: E402


@pytest.fixture()
def rec(monkeypatch):
    st = {"qty": 1, "qty_mode": "drawing", "days": 60, "delivery": "1", "enabled": True}
    monkeypatch.setattr(sa, "settings", lambda: dict(st))
    real = mq.config()
    monkeypatch.setattr(mq, "config", lambda: {**real, "hakudo": {**real["hakudo"], "qty_mode": "drawing"}})
    r = {"id": "T_p001", "page_kind": "drawing", "quote_target": True, "header": {"drawing_no": "AA-1", "quantity": 1}, "extraction": {"status": "DONE", "at": "2020-01-01"}, "process_main": "mill",      # 古い図面でも取り直す
         "precision_class": "general", "material": {"grade": "A5052", "supply_code": "PLATE"}, "dimensions": {"finished_sizes": [12, 36, 85]}, "features": {"setups_estimated": 1}}
    k = key("X1", "6F", "12x36x85", 1)
    r["material_quote_web"] = {"hakudo": {"items": {k: {"ok": True, "unit_price": 900, "total": 900, "qty": 1}}, "confirmed": k}}
    sa.put(r, sa.cond(r), {"ok": True, "unit_price": 950, "total": 950, "qty": 1, "at": "x"})
    return r, st


def opts(r):
    return {o["supplier"]: (o["yen"], bool(o.get("stale"))) for o in material_quote_options(r)}


def change(r, q, update):
    qr.put(r, q, update)
    r["header"]["quantity"] = q


def test_yes_keeps_old_price_until_new_one(rec):
    r, st = rec
    p = qr.plan(r, "5")
    assert p["ask"] and (p["from"], p["to"], len(p["sups"])) == (1, 5, 2) and not qr.plan(r, 1)["need"]
    change(r, 5, True)
    assert opts(r) == {"hakudo": (900, True), "shinx": (950, True)}                      # 前の値段を「更新中」として出す
    assert Estimator().estimate(r)["material"]["yen_per_piece"] == 900
    s, k, ch = ha._state_of(r)
    assert (s, k, ch["qty"]) == ("todo", key("X1", "6F", "12x36x85", 5), 5) and sa._state(r, st)[0] == "todo"
    w = r["material_quote_web"]["hakudo"]
    w["items"][k] = {"ok": True, "unit_price": 700, "total": 3500, "qty": 5}; w["confirmed"] = k
    assert opts(r) == {"hakudo": (700, False), "shinx": (950, True)} and ha._state_of(r)[0] == "done"
    sa.put(r, sa.cond(r), {"ok": False, "error": "在庫なし"})
    assert opts(r) == {"hakudo": (700, False)}                                          # 取れなかった物は、前の値段をやめる
    p = qr.plan(r, 1)
    assert p["ask"] and p["from"] == 5
    change(r, 1, True)                                                                  # 前に取った数量へ戻す: 取り直さず、その時の値段
    assert opts(r)["hakudo"] == (900, False) and opts(r)["shinx"] == (950, False)


def test_no_keeps_price_and_does_not_fetch(rec):
    r, st = rec
    change(r, 5, False)
    assert opts(r) == {"hakudo": (900, False), "shinx": (950, False)}
    assert ha._state_of(r)[0] == "done" and sa._state(r, st)[0] == "done" and qr.view(r) == {"used": 1, "to": 5, "update": False}
    p = qr.plan(r, 1)
    assert p["need"] and not p["ask"]                                                   # 元の数量に戻す時は聞かない
    change(r, 1, True)
    assert qr.FIELD not in r and opts(r) == {"hakudo": (900, False), "shinx": (950, False)}


def test_not_asked_when_qty_does_not_matter(rec, monkeypatch):
    r, st = rec
    st["qty_mode"] = "fixed"
    assert qr.affected(r) == ["hakudo"]
    r["material_pick"] = {"hakudo": {"qty": 10}}                                        # 人が材料候補で決めた数量
    assert not qr.plan(r, 5)["need"] and not qr.plan({"header": {"quantity": 1}}, 5)["need"]


def test_many_materials(rec):
    r, st = rec
    r["materials"] = multi.clean([{"name": "a", "shape": "plate", "grade": "A5052", "sizes": [12, 36, 85], "qty": 2}, {"name": "b", "shape": "plate", "grade": "A5052", "sizes": [15, 50, 60]}])[0]
    r["material_quote_web"] = {}
    for p, y in zip(r["materials"], (100, 300)):
        multi.put(r, "shinx", multi.cond_shinx(r, p)["key"], {"ok": True, "unit_price": y, "total": y, "qty": 1})
    assert opts(r) == {"shinx": (500, False)}
    change(r, 3, True)
    assert opts(r) == {"shinx": (500, True)} and sa._state(r, st)[0] == "todo"
    for p in r["materials"]:
        multi.put(r, "shinx", multi.cond_shinx(r, p)["key"], {"ok": True, "unit_price": 80, "total": 80, "qty": 1})
    assert opts(r) == {"shinx": (240, False)} and sa._state(r, st)[0] == "done"
    r2 = {**r, "header": {**r["header"], "quantity": 3}}
    qr.put(r2, 7, False); r2["header"]["quantity"] = 7
    assert opts(r2) == {"shinx": (240, False)} and sa._state(r2, st)[0] == "done"


def test_reset_brings_back_old_price(rec):
    from quote import list_edit
    r, st = rec
    r["list_edit_orig"] = {"qty": 1}
    change(r, 5, True)
    list_edit.reset(r)
    assert r["header"]["quantity"] == 1 and qr.FIELD not in r and opts(r)["hakudo"] == (900, False)


def test_supplier_order_is_fixed(rec):
    r, _ = rec
    w = r["material_quote_web"]
    r["material_quote_web"] = {"shinx": w["shinx"], "hakudo": w["hakudo"]}                # シンクスが先に取れても
    assert [o["supplier"] for o in material_quote_options(r)] == ["hakudo", "shinx"]
    from quote.estimate import sup_rank
    assert sorted(["zzz", "misumi", "shinx", "aaa", "hakudo"], key=sup_rank) == ["hakudo", "shinx", "misumi", "aaa", "zzz"]
