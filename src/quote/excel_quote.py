"""チェックした図面JSON → 見積書Excel(1ファイル)。【4】見積もり に保存。

シート構成(フォーマットは仮。ユーザーが様式を決めたらこのファイルだけ直す):
  1. 御見積書   … お客様提出用。サンプル実見積書(TR21020018 / TR21030028 / KS21030002)の書式をまねた
  2. 明細(社内) … 上司確認用。材料費・加工費・外注費・原価・販売係数・補正・粗利・状態・理由・数量別単価
  3. 計算根拠   … 図面ごとの加工時間の内訳(どの特徴が何分か)

見積番号: <担当コード><yymm><4桁連番>(実績 TR21030028 と同じ形)。連番は【4】見積もり 内の既存ファイルから決める。
"""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Optional

import yaml
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .paths import CONFIG, OUT

THIN = Side(style="thin", color="000000")
HAIR = Side(style="hair", color="808080")
BOX = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
BOTTOM = Border(bottom=THIN)
FONT = "ＭＳ Ｐゴシック"


def _f(size=10.5, bold=False, color=None):
    return Font(name=FONT, size=size, bold=bold, color=color)


def next_quote_no(staff_code: str, today: date, out_dir: Path = OUT) -> str:
    head = f"{staff_code}{today:%y%m}"
    nums = [int(m.group(1)) for p in out_dir.glob(f"*{head}*") if (m := re.search(head + r"(\d{4})", p.name))]
    return f"{head}{(max(nums) + 1 if nums else 1):04d}"


def build_lines(records: list[dict]) -> list[dict]:
    lines = []
    for r in records:
        e = r.get("estimate") or {}
        h = r.get("header") or {}
        remark = (r.get("adjust") or {}).get("remark") or ""
        if not remark:
            heat = (r.get("heat_treatment") or {})
            if heat.get("code") not in (None, "NONE"):
                remark = " ".join(x for x in [heat.get("hardness") or "", (e.get("outsourcing", {}).get("lines") or [{}])[0].get("label", "")] if x)
        lines.append({"id": r["id"], "drawing_no": h.get("drawing_no") or "", "part_name": (h.get("part_name") or "") + __import__("quote.partial", fromlist=["x"]).suffix(r),
                      "qty": e.get("qty") or h.get("quantity") or 1, "unit_price": e.get("unit_price"),
                      "amount": e.get("amount"), "remark": remark, "rec": r})
    return lines


def _company_load() -> dict:
    from . import company
    return company.load()


def write_quote(records: list[dict], info: dict, out_dir: Path = OUT, company: Optional[dict] = None) -> Path:
    company = company or _company_load()
    d = company.get("defaults", {})
    today = date.fromisoformat(info["date"]) if info.get("date") else date.today()
    no = info.get("quote_no") or next_quote_no(info.get("staff_code") or company.get("staff_code", "XX"), today, out_dir)
    lines = build_lines(records)
    total = sum(l["amount"] or 0 for l in lines)
    wb = Workbook()

    # ================================================================ 1. 御見積書
    ws = wb.active
    ws.title = "御見積書"
    widths = {"A": 4.5, "B": 16, "C": 26, "D": 6, "E": 10.5, "F": 12, "G": 22}
    for k, v in widths.items():
        ws.column_dimensions[k].width = v
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.orientation = "portrait"
    ws.page_setup.fitToWidth = 1
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_options.horizontalCentered = True
    ws.merge_cells("B1:E1")
    ws["B1"] = "御　見　積　書"
    ws["B1"].font = _f(20, True)
    ws["B1"].alignment = Alignment(horizontal="center")
    ws["B1"].border = Border(bottom=Side(style="double"))
    ws["F1"], ws["G1"] = "NO.", no
    ws["G2"] = "見積り作成日"
    ws["G3"] = today.strftime("%Y/%m/%d")
    for c in ("F1", "G1", "G2", "G3"):
        ws[c].font = _f(10)
        ws[c].alignment = Alignment(horizontal="right")
    ws.merge_cells("A4:D4")
    ws["A4"] = f"{info.get('customer', '')}"
    ws["A4"].font = _f(16, True)
    ws["A4"].alignment = Alignment(horizontal="center")
    ws["E4"] = "御中"
    ws["E4"].font = _f(13)
    ws.merge_cells("B5:D5")
    ws["B5"] = info.get("contact") or ""
    ws["B5"].font = _f(12)
    ws["B5"].alignment = Alignment(horizontal="right")
    ws["A6"] = "下記のとおり御見積申し上げます"
    ws["A6"].font = _f(11)
    kv = [("受渡期日", info.get("delivery") or d.get("delivery")), ("受渡場所", info.get("place") or d.get("place")),
          ("取引方法", info.get("terms") or d.get("terms")), ("見積有効期限", info.get("validity") or d.get("validity"))]
    for i, (k, v) in enumerate(kv):
        r = 7 + i
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=2)
        ws.cell(r, 1, k).font = _f(9)
        ws.merge_cells(start_row=r, start_column=3, end_row=r, end_column=4)
        c = ws.cell(r, 3, v)
        c.font = _f(11)
        for col in range(1, 5):
            ws.cell(r, col).border = BOTTOM
    ws["F7"] = company.get("company_name")
    ws["F7"].font = _f(11, True)
    ws["F8"] = company.get("address")
    ws["F9"] = f"TEL {company.get('tel')}"
    ws["F10"] = f"FAX {company.get('fax')}"
    for c in ("F8", "F9", "F10"):
        ws[c].font = _f(9)
    r = 12
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=2)
    ws.cell(r, 1, "見積りタイトル")
    ws.merge_cells(start_row=r, start_column=3, end_row=r, end_column=7)
    ws.cell(r, 3, info.get("title") or "").font = _f(14, True)
    r = 13
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=2)
    ws.cell(r, 1, "合計金額")
    ws.merge_cells(start_row=r, start_column=3, end_row=r, end_column=7)
    ws.cell(r, 3, total).number_format = '"¥"#,##0'
    ws.cell(r, 3).font = _f(16, True)
    for rr in (12, 13):
        ws.row_dimensions[rr].height = 26
        for col in range(1, 8):
            ws.cell(rr, col).border = BOX
            ws.cell(rr, col).alignment = Alignment(horizontal="center", vertical="center")
        ws.cell(rr, 1).font = _f(10)
    head = ["", "図 面 番 号", "品　　　名", "数量", "単　価", "金　　額", "備　　考"]
    r = 14
    for col, h in enumerate(head, start=1):
        c = ws.cell(r, col, h)
        c.font = _f(10)
        c.border = BOX
        c.alignment = Alignment(horizontal="center")
    nrows = max(company.get("rows_per_sheet", 20), len(lines) + (len(info.get("detail") or []) + 2 if info.get("detail") else 0))
    detail = info.get("detail") or []
    for i in range(nrows):
        rr = 15 + i
        ws.row_dimensions[rr].height = 22
        ws.cell(rr, 1, i + 1).alignment = Alignment(horizontal="center", vertical="center")
        if i < len(lines):
            l = lines[i]
            vals = [l["drawing_no"], l["part_name"], l["qty"], l["unit_price"], l["amount"], l["remark"]]
            for col, v in enumerate(vals, start=2):
                c = ws.cell(rr, col, v)
                c.alignment = Alignment(horizontal="center" if col in (2, 3, 4) else "right" if col in (5, 6) else "left",
                                        vertical="center", wrap_text=col in (3, 7), shrink_to_fit=col == 2)
                if col in (5, 6):
                    c.number_format = "#,##0"
                c.font = _f(8.5 if col == 7 else 10.5)
        elif detail and i == len(lines) + 1:
            ws.merge_cells(start_row=rr, start_column=3, end_row=rr, end_column=6)
            ws.cell(rr, 3, "【詳細】").alignment = Alignment(horizontal="center")
        elif detail and len(lines) + 2 <= i < len(lines) + 2 + len(detail):
            ws.merge_cells(start_row=rr, start_column=3, end_row=rr, end_column=6)
            ws.cell(rr, 3, "・" + detail[i - len(lines) - 2]).alignment = Alignment(horizontal="left")
        for col in range(1, 8):
            ws.cell(rr, col).border = BOX
            if ws.cell(rr, col).font.name != FONT:
                ws.cell(rr, col).font = _f(10.5)
    rr = 15 + nrows
    ws.merge_cells(start_row=rr, start_column=3, end_row=rr, end_column=5)
    ws.cell(rr, 3, "1枚目小計").alignment = Alignment(horizontal="center")
    ws.cell(rr, 6, total).number_format = "#,##0"
    ws.cell(rr, 6).font = _f(14, True)
    for col in range(1, 8):
        ws.cell(rr, col).border = Border(top=THIN, bottom=THIN)
    ws.cell(rr + 1, 3, company.get("tax_note")).font = _f(9)
    ws.print_area = f"A1:G{rr + 1}"

    # ================================================================ 2. 明細(社内)
    w2 = wb.create_sheet("明細(社内)")
    cols = ["No", "図面ID", "客先", "図番", "品名", "材質", "仕入区分", "サイズ/径×長", "加工", "表面処理", "熱処理", "数量",
            "材料費/個", "加工費/個", "外注費/個", "原価/個", "販売係数", "補正(合成)", "単価", "金額", "粗利率",
            "単価@1", "単価@5", "単価@10", "状態", "要確認の理由", "抽出者", "ルール版"]
    w2.append([f"見積No. {no}  {info.get('customer', '')}  作成 {today:%Y/%m/%d}  目的: {info.get('purpose', '客先提出')}"])
    w2.append(cols)
    for i, l in enumerate(lines, start=1):
        rec, e = l["rec"], l["rec"].get("estimate") or {}
        dims = rec.get("dimensions") or {}
        size = (f"φ{dims.get('diameter_mm')}×{dims.get('length_mm')}" if dims.get("diameter_mm")
                else "×".join(f"{x:g}" if isinstance(x, (int, float)) else "?" for x in dims.get("finished_sizes") or []))
        corr = 1.0                                  # 売価側の補正(客先)だけ。原価側の補正は原価に入っている(r10.1)
        for v in (e.get("sell_corrections") or {"x": 1.0}).values():
            corr *= v
        cost, up = e.get("cost_per_piece") or 0, e.get("unit_price") or 0
        t = e.get("tiers") or {}
        w2.append([i, rec["id"], (rec.get("header") or {}).get("customer"), l["drawing_no"], l["part_name"],
                   (rec.get("material") or {}).get("grade"), (rec.get("material") or {}).get("supply_code"), size,
                   e.get("process_label"), (rec.get("surface") or {}).get("code"), (rec.get("heat_treatment") or {}).get("code"),
                   l["qty"], (e.get("material") or {}).get("yen_per_piece"), (e.get("machining") or {}).get("yen_per_piece"),
                   (e.get("outsourcing") or {}).get("yen_per_piece"), cost, e.get("sell_factor"), round(corr, 3), up, l["amount"],
                   round(1 - cost / up, 3) if up else None, (t.get("1") or {}).get("unit_price"), (t.get("5") or {}).get("unit_price"),
                   (t.get("10") or {}).get("unit_price"), e.get("status"), " / ".join(e.get("reasons") or []),
                   (rec.get("extraction") or {}).get("by"), e.get("rule_version")])
    for c in w2[2]:
        c.font = _f(10, True)
        c.fill = PatternFill("solid", fgColor="DDEBF7")
    for row in w2.iter_rows(min_row=3):
        for c in row:
            c.font = _f(10)
            if isinstance(c.value, (int, float)) and c.column not in (1, 12, 17, 18, 21):
                c.number_format = "#,##0"
        row[20].number_format = "0.0%"
        if row[24].value and row[24].value != "OK":
            row[24].fill = PatternFill("solid", fgColor="FCE4D6")
    for i, wdt in enumerate([4, 26, 22, 16, 22, 10, 14, 16, 12, 10, 10, 6, 10, 10, 10, 10, 8, 8, 10, 11, 8, 9, 9, 9, 12, 50, 18, 12], start=1):
        w2.column_dimensions[get_column_letter(i)].width = wdt
    w2.freeze_panes = "C3"
    for w in (w2,):
        w.page_setup.orientation = "landscape"
        w.page_setup.paperSize = w.PAPERSIZE_A3
        w.page_setup.fitToWidth, w.page_setup.fitToHeight = 1, 0
        w.sheet_properties.pageSetUpPr.fitToPage = True

    # ================================================================ 3. 計算根拠
    w3 = wb.create_sheet("計算根拠")
    w3.append(["図面ID", "区分", "項目", "個数", "単位(分)", "分", "レート", "円"])
    for c in w3[1]:
        c.font = _f(10, True)
    for l in lines:
        e = l["rec"].get("estimate") or {}
        m = e.get("material") or {}
        w3.append([l["id"], "材料", f"{m.get('grade')} {m.get('supply_code')} 素材{m.get('stock_dims_mm')} {m.get('stock_kg')}kg "
                   f"×{m.get('base_yen_per_kg')}円/kg ×k1 {m.get('k1')} ×k2 {m.get('k2')}", None, None, None, None, m.get("yen_per_piece")])
        for it in (e.get("machining") or {}).get("items", []):
            w3.append([l["id"], "ロット" if it["kind"] == "lot" else "1個", it["name"], it.get("count"), it.get("unit_min"),
                       it["minutes"], it["rate"], it.get("yen")])
        for o in (e.get("outsourcing") or {}).get("lines", []):
            w3.append([l["id"], "外注(ロット)", o.get("label"), o.get("amount"), None, None, o.get("basis"), (o.get("lot_yen") or 0) + (o.get("shipping") or 0)])
    for i, wdt in enumerate([30, 10, 60, 6, 8, 8, 12, 10], start=1):
        w3.column_dimensions[get_column_letter(i)].width = wdt
    w3.page_setup.fitToWidth, w3.page_setup.fitToHeight = 1, 0
    w3.sheet_properties.pageSetUpPr.fitToPage = True

    out_dir.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r'[\\/:*?"<>|]', "_", info.get("customer") or "客先未定")[:30]
    path = out_dir / f"見積_{no}_{safe}.xlsx"
    wb.save(path)
    meta = {"quote_no": no, "date": str(today), "info": info, "total": total,
            "lines": [{k: v for k, v in l.items() if k != "rec"} for l in lines], "excel": path.name}
    path.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path
