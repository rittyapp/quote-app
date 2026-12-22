"""一覧の一括Excel出力(2026-12-22)"""
import io
import sys
from pathlib import Path

import openpyxl
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import list_excel as le  # noqa: E402

ROW = {"id": "a", "drawing_no": "DWG-1", "part_name": "ベース", "grade": "A5052", "size": "10×30×150", "qty": 2, "unit_price": 500, "amount": 1000, "cost": 400,
       "sup": {"hakudo": {"yen": 900}, "shinx": {"yen": 1308, "delivery": "受注後中1日", "spec": "4F 10x30x150"}}}


@pytest.fixture(autouse=True)
def _tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(le, "OUT", tmp_path / "o")
    monkeypatch.setattr(le, "FORMS", tmp_path / "o" / "f")


def _tpl(rows=1, total=True):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "部品一覧"
    ws.append([])
    for i, h in enumerate(["No.", "図番", "材質", "寸法", "員数", "白銅", "シンクス", "差額"], 1):
        ws.cell(3, i, h)
    ws["B4"], ws["F4"], ws["H4"] = "見本", 1, "=G4-F4"
    ws["F4"].number_format = "#,##0"
    if total:
        r = 4 + rows
        ws.cell(r, 5, "合計")
        ws.cell(r, 6, f"=SUM(F4:F{r - 1})")
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def _open(p):
    return openpyxl.load_workbook(p).active


@pytest.mark.parametrize("rows", [1, 3])
def test_template_rows_grow_and_total_follows(rows):
    fid = le.register("外注用", "x.xlsx", _tpl(rows))["id"]
    assert le.forms()[0]["mapping"]["cols"] == {"A": "no", "B": "drawing_no", "C": "grade", "D": "size", "E": "qty", "F": "hakudo_yen", "G": "shinx_yen"}
    ws = _open(le.OUT / le.export([ROW] * 5, fid)["name"])
    assert [ws.cell(r, 2).value for r in range(4, 9)] == ["DWG-1"] * 5
    assert [ws.cell(r, 8).value for r in (4, 8)] == ["=G4-F4", "=G8-F8"]
    assert ws["E9"].value == "合計" and ws["F9"].value == "=SUM(F4:F8)"
    assert ws["F8"].number_format == "#,##0" and ws["G5"].value == 1308


def test_fewer_items_clear_samples():
    fid = le.register("", "一覧.xlsx", _tpl(3))["id"]
    ws = _open(le.OUT / le.export([ROW], fid)["name"])
    assert ws["B4"].value == "DWG-1" and ws["B5"].value is None and ws["E7"].value == "合計"


def test_standard_and_edit():
    r = le.export([ROW, ROW])
    ws = _open(le.OUT / r["name"])
    assert ws["B2"].value == "DWG-1" and ws["A3"].value == 2 and "シンクス 単価" in [c.value for c in ws[1]]
    fid = le.register("x", "x.xlsx", _tpl())["id"]
    le.set_col(fid, "C", "shinx_delivery")
    assert _open(le.OUT / le.export([ROW])["name"])["C4"].value == "受注後中1日"
    le.set_default("")
    assert le.export([ROW])["form"] == "図面一覧"
    le.delete(fid)
    assert le.forms() == []


def test_no_header_is_refused():
    b = io.BytesIO()
    openpyxl.Workbook().save(b)
    with pytest.raises(ValueError, match="見出し"):
        le.register("x", "x.xlsx", b.getvalue())
