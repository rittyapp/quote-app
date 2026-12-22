"""材料見積(2026-10-27): 候補の選び方・人の値の優先・白銅の公式フォーマット(CSV CP932・貼付けExcel)"""
import csv

import openpyxl

from quote import material_quote as mq


def _rec(i, **kw):
    r = {"id": f"x{i}_p001", "header": {"drawing_no": f"Z-{i}", "quantity": 3}}
    r.update(kw)
    return r


def test_export_hakudo(tmp_path):
    ok = _rec(1, material_candidates=[
        {"supplier": "hakudo", "status": "ok", "code": "152000", "name": "52S切板", "process_code": "KP", "size": "10x100x100", "rank": 2},
        {"supplier": "hakudo", "status": "ok", "code": "117000", "name": "17S切板", "process_code": "GP", "size": "10x50x50", "rank": 1}])
    none = _rec(2, material_candidates=[{"supplier": "hakudo", "status": "none", "reason": "SS400 は白銅の一覧に無い"}])
    human = _rec(3, material_candidates=[{"supplier": "hakudo", "status": "none", "reason": "x"}])
    mq.set_pick(human, "hakudo", {"code": "175310", "process_code": "HC", "size": "10 × 2000", "qty": "5"})
    res = mq.export([ok, none, human], "hakudo", tmp_path, {"staff_name": "テスト担当"})
    assert res["rows"] == 2 and res["skipped"][0]["reason"].startswith("白銅対象なし")
    csvp = [f for f in res["files"] if f.endswith(".csv")][0]
    rows = list(csv.reader(open(csvp, encoding="cp932", newline="")))
    assert rows[0][0] == "ご担当者名" and len(rows[0]) == 34
    head = rows[0]
    a, b = dict(zip(head, rows[1])), dict(zip(head, rows[2]))
    assert a["※商品"] == "117000" and a["加工方法"] == "GP" and a["※寸法"] == "10x50x50" and a["※員数"] == "10"  # 1番目の候補。員数は設定の export_qty(白銅は10。2026-10-30 ユーザー指示)
    assert b["※商品"] == "175310" and b["※寸法"] == "10x2000" and b["※員数"] == "10" and b["ご担当者名"] == "テスト担当"   # 人の値が優先
    xl = [f for f in res["files"] if f.endswith(".xlsx")]          # Excel は設定(outputs)に入れている時だけ作る。今は CSV だけ
    if not xl:
        return
    ws = openpyxl.load_workbook(xl[0]).worksheets[0]
    assert [c.value for c in ws[2]][:4] == ["117000", "GP", "10x50x50", 10]
