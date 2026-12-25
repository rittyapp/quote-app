"""見積書Excelの出力(2026-12-20 ユーザー指示)。

流れ: 見積書フォーマット(ユーザーのExcel)を登録 → 解析(割り振りの決定 = mapping.yaml) → 図面を選んで「見積書出力」→ 型に書き込んで【4】提出用見積もり に保存・ダウンロード。

フォルダ(ユーザーが開いて触れる場所): 【4】提出用見積もり\\見積書フォーマット\\<フォーマット名>\\
    原本.xlsm|xlsx   ユーザーが渡したExcelそのまま。開いて直しても見積アプリには影響しない(控え)
    見積書の型.xlsx  アプリが書き込むExcel。原本からマクロを外し、合計などの計算を直したもの。
                     文字の大きさ・罫線・崩れたレイアウトを直すのは自由。セルを足す/消す/動かす時だけ「再解析」を押す
    mapping.yaml     どのセルに何を入れるか(解析の結果。解析AIも同じ形で書ける)
    meta.yaml        名前・登録日・解析メモ
    解析依頼.md      「解析AIに頼む」を押した時に作る依頼文

書き込みは Excel の XML を直接直す(押印の画像・書式・印刷設定・図形を壊さないため。openpyxl で保存し直さない)。
外部ライブラリ: openpyxl, PyYAML(XML は標準の xml.etree。lxml は見積アプリのPCに入っていないので使わない 2026-12-20)。
"""
from __future__ import annotations

import html
import io
import json
import re
import shutil
import threading
import unicodedata
import zipfile
from datetime import date, datetime
from pathlib import Path
from typing import Optional

import yaml
import xml.etree.ElementTree as ET
from openpyxl.utils import column_index_from_string, get_column_letter
from openpyxl.utils.cell import coordinate_from_string

from .paths import BASE, CONFIG, DATA

QUOTE_OUT = BASE / "【4】提出用見積もり"
FORMS = QUOTE_OUT / "見積書フォーマット"
HISTORY = DATA / "db" / "quote_history.jsonl"
OWN_STAFF = DATA / "db" / "own_staff.json"        # 自社の担当者の一覧(見積書を出す時に選ぶ。2026-12-21 ユーザー指示)
CUST_INFO = DATA / "db" / "customer_info.yaml"
_LOCK = threading.RLock()
NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_N = "{%s}" % NS

# ---------------------------------------------------------------- 文字の正規化
def _n(s) -> str:
    return re.sub(r"[\s　]+", "", unicodedata.normalize("NFKC", str(s if s is not None else ""))).lower()


def safe_name(s: str, limit: int = 40) -> str:
    """ファイル名に使える文字だけ(文字・数字・空白・. _ -)にする"""
    t = re.sub(r"[^\w\s.\-]", "", unicodedata.normalize("NFKC", str(s or "")), flags=re.U).strip()
    t = re.sub(r"\s+", " ", t)
    return t[:limit].strip(" .") or "名称未設定"



# ---------------------------------------------------------------- XML(標準ライブラリだけで、Excel が読める形を保って直す)
def _xparse(data: bytes):
    """XML を読む。名前空間の接頭辞(x14ac・xr など)を元のまま書き戻せるように登録し、元の開始タグを覚えておく"""
    txt = data.decode("utf-8")
    for pre, uri in re.findall(r'xmlns(?::([\w.-]+))?="([^"]+)"', txt):
        try:
            ET.register_namespace(pre or "", uri)
        except ValueError:
            pass
    body = re.sub(r"^\ufeff?\s*<\?xml[^>]*\?>", "", txt)
    m = re.match(r"\s*(<[^!?][^>]*?>)", body)
    return ET.fromstring(data), (m.group(1) if m else None)


def _xdump(root, start: Optional[str]) -> bytes:
    """書き戻す。ルートの開始タグは元のまま(mc:Ignorable が使う接頭辞の宣言を落とさないため)"""
    out = ET.tostring(root, encoding="unicode")
    if start and not start.endswith("/>"):
        m = re.match(r"<[^>]*?>", out)
        if m and not m.group(0).endswith("/>"):
            new_attrs = dict(re.findall(r'\s(xmlns(?::[\w.-]+)?)="([^"]*)"', m.group(0)))
            have = set(re.findall(r'\s(xmlns(?::[\w.-]+)?)=', start))
            extra = "".join(f' {k}="{v}"' for k, v in new_attrs.items() if k not in have)
            out = start[:-1] + extra + ">" + out[m.end():]
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n' + out).encode("utf-8")


def _after(parent, prev, new):
    """prev の次に new を入れる(prev が None なら先頭)"""
    if prev is None:
        parent.insert(0, new)
    else:
        parent.insert(list(parent).index(prev) + 1, new)

# ---------------------------------------------------------------- 低レベル: Excel(xlsx/xlsm) の XML を直す
class Book:
    """xlsx/xlsm を zip のまま扱い、1枚のシートのセルを直す。押印の画像・図形・書式は触らない。"""

    def __init__(self, data: bytes):
        self.zin = zipfile.ZipFile(io.BytesIO(data))
        self.parts = {i.filename: self.zin.read(i.filename) for i in self.zin.infolist()}
        self.order = [i.filename for i in self.zin.infolist()]
        self.sheet_path = None
        self.sheet_name = None
        self.root = None

    # -- シートを選ぶ
    def open_sheet(self, name: Optional[str] = None) -> "Book":
        wb, _ = _xparse(self.parts["xl/workbook.xml"])
        rels, _ = _xparse(self.parts["xl/_rels/workbook.xml.rels"])
        rid2t = {r.get("Id"): r.get("Target") for r in rels}
        sheets = wb.find(_N + "sheets")
        pick = None
        for s in sheets:
            if name and s.get("name") == name:
                pick = s
        pick = pick if pick is not None else sheets[0]
        rid = pick.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
        t = rid2t[rid].lstrip("/")
        self.sheet_path = t if t.startswith("xl/") else "xl/" + t
        self.sheet_name = pick.get("name")
        self.root, self._start = _xparse(self.parts[self.sheet_path])
        self.sd = self.root.find(_N + "sheetData")
        return self

    # -- マクロ・計算キャッシュを外して xlsx にする
    def to_xlsx(self) -> "Book":
        ct = self.parts["[Content_Types].xml"].decode("utf-8")
        ct = ct.replace("application/vnd.ms-excel.sheet.macroEnabled.main+xml", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml")
        ct = re.sub(r'<Override PartName="/xl/vbaProject.bin"[^>]*/>', "", ct)
        ct = re.sub(r'<Override PartName="/xl/calcChain.xml"[^>]*/>', "", ct)
        self.parts["[Content_Types].xml"] = ct.encode("utf-8")
        rel = self.parts["xl/_rels/workbook.xml.rels"].decode("utf-8")
        rel = re.sub(r'<Relationship [^>]*Target="vbaProject.bin"[^>]*/>', "", rel)
        rel = re.sub(r'<Relationship [^>]*Target="calcChain.xml"[^>]*/>', "", rel)
        self.parts["xl/_rels/workbook.xml.rels"] = rel.encode("utf-8")
        for k in ("xl/vbaProject.bin", "xl/calcChain.xml", "xl/vbaProjectSignature.bin"):
            self.parts.pop(k, None)
        return self

    def full_calc(self) -> "Book":
        """開いた時に Excel が全部計算し直す(こちらで書いた計算結果が古くても直る)"""
        wb, st = _xparse(self.parts["xl/workbook.xml"])
        cp = wb.find(_N + "calcPr")
        if cp is None:
            cp = ET.Element(_N + "calcPr")
            anchor = None
            for tag in ("definedNames", "externalReferences", "functionGroups", "sheets"):
                anchor = wb.find(_N + tag)
                if anchor is not None:
                    break
            _after(wb, anchor, cp)
        cp.set("fullCalcOnLoad", "1")
        self.parts["xl/workbook.xml"] = _xdump(wb, st)
        return self

    # -- セルの読み書き
    def _row(self, r: int):
        prev = None
        for row in self.sd:
            n = int(row.get("r"))
            if n == r:
                return row
            if n > r:
                break
            prev = row
        new = ET.Element(_N + "row", r=str(r))
        _after(self.sd, prev, new)
        return new

    def cell(self, addr: str, create: bool = True):
        col, r = coordinate_from_string(addr)
        ci = column_index_from_string(col)
        row = self._row(r) if create else next((x for x in self.sd if int(x.get("r")) == r), None)
        if row is None:
            return None
        prev = None
        for c in row:
            cc = column_index_from_string(coordinate_from_string(c.get("r"))[0])
            if cc == ci:
                return c
            if cc > ci:
                break
            prev = c
        if not create:
            return None
        new = ET.Element(_N + "c", r=addr)
        _after(row, prev, new)
        return new

    def set(self, addr: str, value=None, formula: Optional[str] = None, cached=None):
        """値(文字・数)か計算式を入れる。書式(s=)は残す。cached=計算式の保存値(Excelが開く時に計算し直す)"""
        c = self.cell(addr)
        for ch in list(c):
            c.remove(ch)
        for a in ("t",):
            if a in c.attrib:
                del c.attrib[a]
        if formula is not None:
            f = ET.SubElement(c, _N + "f")
            f.text = formula.lstrip("=")
            if cached is not None:
                if isinstance(cached, str):
                    c.set("t", "str")
                v = ET.SubElement(c, _N + "v")
                v.text = str(cached)
        elif value is None or value == "":
            return
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            v = ET.SubElement(c, _N + "v")
            v.text = repr(float(value)) if isinstance(value, float) and not float(value).is_integer() else str(int(value))
        else:
            c.set("t", "inlineStr")
            is_ = ET.SubElement(c, _N + "is")
            t = ET.SubElement(is_, _N + "t")
            t.text = str(value)
            t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")

    def clear(self, addr: str):
        c = self.cell(addr, create=False)
        if c is not None:
            for ch in list(c):
                c.remove(ch)
            c.attrib.pop("t", None)

    def get(self, addr: str):
        c = self.cell(addr, create=False)
        if c is None:
            return None
        f = c.find(_N + "f")
        if f is not None:
            return "=" + (f.text or "")
        if c.get("t") == "inlineStr":
            return "".join(c.itertext())
        if c.get("t") == "s":                       # 共有文字列(型に元からある文字。先頭の空白も含めて返す)
            v = c.find(_N + "v")
            return self._sst()[int(v.text)] if v is not None and v.text and v.text.isdigit() and int(v.text) < len(self._sst()) else None
        v = c.find(_N + "v")
        return None if v is None else v.text

    def _sst(self) -> list:
        if getattr(self, "_sst_cache", None) is None:
            out = []
            if "xl/sharedStrings.xml" in self.parts:
                root = ET.fromstring(self.parts["xl/sharedStrings.xml"])
                for si in root.findall(_N + "si"):
                    parts = [si.find(_N + "t")] + [r.find(_N + "t") for r in si.findall(_N + "r")]   # ふりがな(rPh)は除く
                    out.append("".join((t.text or "") for t in parts if t is not None))
            self._sst_cache = out
        return self._sst_cache

    # -- 印刷範囲・改ページ(2枚目まで使う時)
    def print_area(self, ref: Optional[str]):
        wb, st = _xparse(self.parts["xl/workbook.xml"])
        dn = wb.find(_N + "definedNames")
        if dn is None:
            return
        for d in dn:
            if d.get("name") == "_xlnm.Print_Area" and ref is not None:
                old = re.search(r"\$?([A-Z]+)\$?(\d+):\$?([A-Z]+)\$?(\d+)", d.text or "")
                if old:                                  # 行は型のまま、右端の列だけ広げる
                    col = re.match(r"\$?[A-Z]+\$?\d+:\$?([A-Z]+)", ref).group(1)
                    if column_index_from_string(col) > column_index_from_string(old.group(3)):
                        d.text = "'%s'!$%s$%s:$%s$%s" % (self.sheet_name, old.group(1), old.group(2), col, old.group(4))
                else:
                    d.text = "'%s'!%s" % (self.sheet_name, ref)
        self.parts["xl/workbook.xml"] = _xdump(wb, st)

    def save(self) -> bytes:
        self.parts[self.sheet_path] = _xdump(self.root, self._start)
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            names = [n for n in self.order if n in self.parts] + [n for n in self.parts if n not in self.order]
            for n in names:
                z.writestr(n, self.parts[n])
        return out.getvalue()


def _serial(d: date) -> int:
    return (d - date(1899, 12, 30)).days


# ---------------------------------------------------------------- 解析(ひな形 → mapping)
# 見出し語 → 項目。上から順に最初に合った項目になる(「見積り作成日」が「見積りタイトル」と混ざらないように具体的な順)
FIELD_RULES = [
    ("quote_no", r"固有番号|見積(り)?(番号|no\b)|見積書(番号|no\b)"),
    ("quote_date", r"作成日|見積日|発行日"),
    ("output_date", r"出力日|提出日"),
    ("title", r"タイトル|件名"),
    ("total", r"合計金額|御?見積金額|総合計|ご請求金額"),
    ("delivery", r"受渡期日|納期|納入期日"),
    ("place", r"受渡場所|納入場所"),
    ("terms", r"取引方法|支払条件|お支払"),
    ("validity", r"有効期限|見積有効"),
    ("staff", r"(弊社|当社|自社)\s*担当|営業担当|作成者|担当印"),     # 自社の担当者(2026-12-21)。客先の担当者より先に見る
    ("contact", r"担当者|ご担当"),
    ("customer", r"^(客先|御客様|お客様|宛先|得意先)"),
]
FIELD_LABEL = {"customer": "客先", "contact": "担当者名", "quote_no": "見積番号", "quote_date": "見積り作成日", "output_date": "出力日", "title": "見積りタイトル",
               "staff": "自社の担当者", "total": "合計金額", "delivery": "受渡期日", "place": "受渡場所", "terms": "取引方法", "validity": "有効期限",
               "company_tel": "自社TEL", "company_fax": "自社FAX", "company_address": "自社住所"}
# 値を入れる場所: 「見出しの文字そのものを置き換える」(placeholder) か「見出しの右の欄」(label)。罫線の有る空欄が右に有れば後者
COL_RULES = [("drawing_no", r"図面?番号|図番"), ("part_name", r"品名|品目|名称|部品名"), ("qty", r"^数量$|^数$"), ("unit_price", r"単価"),
             ("amount", r"^金額|金額$"), ("remark", r"備考|摘要")]


def _bordered(cell) -> bool:
    b = cell.border
    return any(getattr(b, s) is not None and getattr(b, s).style for s in ("left", "right", "top", "bottom"))


def analyze(xlsx: bytes, sheet: Optional[str] = None) -> dict:
    """ひな形Excelを調べて、どのセルに何を入れるか(mapping)を決める。決められなかった物は warnings に書く(解析AIが直す所)"""
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(xlsx))
    ws = wb[sheet] if sheet and sheet in wb.sheetnames else wb.worksheets[0]
    merged = {}
    for mr in ws.merged_cells.ranges:
        merged[(mr.min_row, mr.min_col)] = mr
    covered = {(r, c) for mr in ws.merged_cells.ranges for r in range(mr.min_row, mr.max_row + 1) for c in range(mr.min_col, mr.max_col + 1)
               if (r, c) != (mr.min_row, mr.min_col)}
    warns, notes = [], []
    cells = [(c.row, c.column, c.value) for row in ws.iter_rows() for c in row if c.value is not None and (c.row, c.column) not in covered]

    # ---- 明細の表
    blocks = []
    best = None
    for r in sorted({x[0] for x in cells}):
        hits = []
        for (rr, cc, v) in cells:
            if rr != r or not isinstance(v, str):
                continue
            t = _n(v)
            for key, rx in COL_RULES:
                if re.search(rx, t):
                    hits.append((cc, key))
                    break
        if len({k for _, k in hits}) >= 4:
            best = (r, sorted(hits))
            break
    if best:
        hr, hits = best
        cur = None
        for cc, key in hits:
            if cur is None or key in cur["cols"]:
                cur = {"cols": {}}
                blocks.append(cur)
            cur["cols"][key] = cc
        for b in blocks:
            cols = b["cols"]
            dc = cols.get("drawing_no") or min(cols.values())
            nc = dc - 1
            v = ws.cell(hr + 1, nc).value if nc >= 1 else None
            if isinstance(v, (int, float)) or (isinstance(v, str) and v.startswith("=")):
                cols["no"] = nc
            end = None
            for r in range(hr + 1, hr + 200):
                texts = " ".join(_n(ws.cell(r, c).value) for c in cols.values() if c != cols.get("no"))
                texts += _n(ws.cell(r, min(cols.values())).value)
                if re.search(r"小計|合計", texts):
                    end = r
                    break
                if r - hr > 120:
                    break
            b["first_row"] = hr + 1
            b["rows"] = (end - hr - 1) if end else 20
            if end is None:
                warns.append("明細の終わり(小計の行)が見つかりません。rows(行数)を確かめてください")
            else:
                ac = cols.get("amount")
                if ac:
                    b["subtotal_row"] = end
                    b["subtotal"] = get_column_letter(ac) + str(end)
                    if (end, ac) in covered:     # 結合の左上へ
                        for (mr_r, mr_c), mr in merged.items():
                            if mr.min_row <= end <= mr.max_row and mr.min_col <= ac <= mr.max_col:
                                b["subtotal"] = get_column_letter(mr_c) + str(mr_r)
    else:
        warns.append("明細の表(図面番号・品名・数量・単価・金額 などの見出し行)が見つかりません。解析AIに割り振りを頼んでください")
    in_table = set()
    for b in blocks:
        for r in range(b["first_row"] - 1, b["first_row"] + b["rows"] + 1):
            for c in b["cols"].values():
                in_table.add((r, c))

    # ---- 単票の項目
    fields: dict = {}
    for (r, c, v) in cells:
        if not isinstance(v, str) or (r, c) in in_table or v.startswith("="):
            continue
        t = _n(v)
        if not t or len(t) > 30:
            continue
        key = next((k for k, rx in FIELD_RULES if re.search(rx, t)), None)
        extra = None
        if key is None:
            if re.match(r"^tel", t):
                key, extra = "company_tel", re.sub(r"\S*$", "{value}", v.strip()) if False else "TEL {value}"
            elif re.match(r"^fax", t):
                key, extra = "company_fax", "FAX {value}"
            elif re.search(r"[都道府県].*[市町村郡区].*\d", t) and "株式会社" not in t:
                key, extra = "company_address", "{value}"
        if key is None:
            continue
        mr = merged.get((r, c))
        right = (mr.max_col if mr else c) + 1
        target = None
        if key.startswith("company_"):
            target = (r, c)
        elif key in ("customer", "contact", "quote_no", "quote_date", "output_date"):
            nb = ws.cell(r, right)
            target = (r, right) if (nb.value is None and _bordered(nb) and (r, right) not in covered and key not in ("quote_date", "output_date", "quote_no")) else (r, c)
        else:
            tgt = ws.cell(r, right)
            if tgt.value is not None and isinstance(tgt.value, str) and tgt.value.startswith("="):
                continue                              # 計算式の欄(例 見積りタイトルの2枚目 =D11)はそのまま
            target = (r, right)
        addr = get_column_letter(target[1]) + str(target[0])
        f = fields.setdefault(key, {"cells": []})
        f["cells"].append(addr)
        if extra:
            f["template"] = extra
        if key in ("quote_date", "output_date"):
            f["format"] = "date"
    # 合計金額: 小計の合計
    if "total" in fields:
        subs = [b["subtotal"] for b in blocks if b.get("subtotal")]
        if subs:
            fields["total"]["formula"] = "+".join(subs)
        elif blocks:
            fields["total"]["formula"] = "+".join("SUM(%s%d:%s%d)" % (get_column_letter(b["cols"]["amount"]), b["first_row"], get_column_letter(b["cols"]["amount"]), b["first_row"] + b["rows"] - 1) for b in blocks if b["cols"].get("amount"))
    else:
        warns.append("合計金額の欄が見つかりません(見出し『合計金額』の右の欄)")
    for must in ("customer", "quote_no"):
        if must not in fields:
            warns.append(f"{FIELD_LABEL[must]}の欄が見つかりません")
    # 型に残っている既定の文字(例 『御社指定場所にて』)は、客先に決めが無い時の既定として使う
    for key in ("delivery", "place", "terms", "validity"):
        f = fields.get(key)
        if f:
            a = f["cells"][0]
            v = ws[a].value
            if isinstance(v, str) and v.strip() and not v.startswith("="):
                f["keep_if_empty"] = True

    mp = {"version": 1, "sheet": ws.title, "fields": fields,
          "blocks": [{"first_row": b["first_row"], "rows": b["rows"], **{k: get_column_letter(v) for k, v in b["cols"].items()},
                      **({"subtotal": b["subtotal"]} if b.get("subtotal") else {})} for b in blocks]}
    # 1枚目・2枚目の自社欄は同じ値を入れる(型の右側の写しの打ち間違いを直す)
    mp["notes"] = notes
    mp["warnings"] = warns
    return mp


def check_mapping(mp: dict, xlsx: bytes) -> list:
    """割り振りが型に合っているか確かめる(解析AIが書いた mapping にも使う)。直す必要のある所だけ返す"""
    import openpyxl
    out = []
    try:
        wb = openpyxl.load_workbook(io.BytesIO(xlsx))
    except Exception as e:  # noqa: BLE001
        return [f"Excelを開けません: {e}"]
    ws = wb[mp["sheet"]] if mp.get("sheet") in wb.sheetnames else wb.worksheets[0]
    merged_cov = {(r, c) for mr in ws.merged_cells.ranges for r in range(mr.min_row, mr.max_row + 1) for c in range(mr.min_col, mr.max_col + 1)
                  if (r, c) != (mr.min_row, mr.min_col)}
    def cov(a):
        col, r = coordinate_from_string(a)
        return (r, column_index_from_string(col)) in merged_cov
    for k, f in (mp.get("fields") or {}).items():
        for a in f.get("cells") or []:
            try:
                coordinate_from_string(a)
            except Exception:  # noqa: BLE001
                out.append(f"{FIELD_LABEL.get(k, k)}: セル番地『{a}』が正しくありません")
                continue
            if cov(a):
                out.append(f"{FIELD_LABEL.get(k, k)}: {a} は結合されたセルの左上ではありません")
            v = ws[a].value
            if isinstance(v, str) and v.startswith("=") and not f.get("formula"):
                out.append(f"{FIELD_LABEL.get(k, k)}: {a} には計算式が入っています(上書きされます)")
    bl = mp.get("blocks") or []
    if not bl:
        out.append("明細の表(blocks)がありません")
    for i, b in enumerate(bl, 1):
        for k in ("drawing_no", "part_name", "qty", "unit_price", "amount"):
            if not b.get(k):
                out.append(f"明細{i}: {k} の列がありません")
        if int(b.get("rows") or 0) < 1:
            out.append(f"明細{i}: rows(行数)が0です")
    return out


# ---------------------------------------------------------------- 型を作る(原本 → 見積書の型.xlsx)
def make_template(original: bytes, mp: dict) -> tuple[bytes, list]:
    """原本からマクロを外し、合計金額・小計の計算を直した型を作る。直した内容も返す(画面の『解析メモ』)"""
    bk = Book(original).to_xlsx().open_sheet(mp.get("sheet"))
    notes = []
    for k, f in (mp.get("fields") or {}).items():
        if f.get("formula"):
            for a in f["cells"]:
                if (bk.get(a) or "") != "=" + f["formula"]:
                    bk.set(a, formula=f["formula"])
                    notes.append(f"{FIELD_LABEL.get(k, k)}({a})に計算式 ={f['formula']} を入れた")
    for b in mp.get("blocks") or []:
        if b.get("subtotal"):
            a = b["subtotal"]
            ac, fr, n = b["amount"], b["first_row"], b["rows"]
            want = f"SUM({ac}{fr}:{ac}{fr + n - 1})"
            if not (bk.get(a) or "").upper().startswith("=SUM"):
                bk.set(a, formula=want)
                notes.append(f"小計({a})に計算式 ={want} を入れた")
    if any(b for b in (mp.get("blocks") or [])):
        notes.append("マクロ(VBA)は外して、ふつうのExcel(.xlsx)にした。押印の画像・罫線・印刷設定はそのまま")
    return bk.full_calc().save(), notes


# ---------------------------------------------------------------- 出力
def _fmt_value(f: dict, value):
    t = f.get("template") or "{value}"
    return t.replace("{value}", str(value))


def render(template: bytes, mp: dict, ctx: dict, items: list) -> bytes:
    """型に書き込んだExcelを返す。items = [{drawing_no, part_name, qty, unit_price, amount, remark}] (型の行数以内)"""
    bk = Book(template).open_sheet(mp.get("sheet"))
    F = mp.get("fields") or {}
    today = ctx.get("output_date") or date.today()
    def put(key, value, as_date=False):
        f = F.get(key)
        if not f:
            return
        if value in (None, ""):
            if f.get("keep_if_empty") or key in ("customer", "contact", "title", "quote_no"):
                if key in ("customer", "contact", "title", "quote_no") and key != "quote_no":
                    for a in f["cells"]:                       # 見出しの文字(『客先』『担当者名』)をそのまま出さず空にする
                        bk.set(a, value=" ")
            return
        for a in f["cells"]:
            if as_date or f.get("format") == "date":
                bk.set(a, value=_serial(value))
            else:
                keep = re.match(r"^(\s*)", str(bk.get(a) or "")).group(1) if f.get("keep_prefix_space", True) and key.startswith("company_") else ""
                bk.set(a, value=keep + _fmt_value(f, value))
    c = ctx
    put("customer", c.get("customer_line"))
    put("contact", c.get("contact_line"))
    put("staff", c.get("staff"))
    put("quote_no", c.get("quote_no"))
    put("quote_date", c.get("quote_date") or today, True)
    put("output_date", today, True)
    for k in ("delivery", "place", "terms", "validity", "title"):
        put(k, c.get(k))
    co = c.get("company") or {}
    put("company_tel", co.get("tel"))
    put("company_fax", co.get("fax"))
    put("company_address", co.get("address"))
    # ---- 明細
    pos = 0
    sub_cached = {}
    used_blocks = 0
    for b in mp.get("blocks") or []:
        n = int(b["rows"])
        chunk = items[pos:pos + n]
        pos += n
        if chunk or used_blocks == 0:
            used_blocks += 1
        sub = 0
        for i in range(n):
            r = b["first_row"] + i
            it = chunk[i] if i < len(chunk) else None
            for key in ("drawing_no", "part_name", "qty", "unit_price", "amount", "remark"):
                col = b.get(key)
                if not col:
                    continue
                a = f"{col}{r}"
                if it is None:
                    bk.clear(a)
                    continue
                if key == "amount":
                    q, u, am = it.get("qty"), it.get("unit_price"), it.get("amount")
                    if u is None or q is None:
                        bk.clear(a)
                    elif am is not None and abs(float(q) * float(u) - float(am)) < 1:
                        bk.set(a, formula=f"{b['qty']}{r}*{b['unit_price']}{r}", cached=int(round(float(q) * float(u))))
                    else:
                        bk.set(a, value=am if am is not None else int(round(float(q) * float(u))))
                    sub += int(round(float(am if am is not None else float(q) * float(u)))) if (u is not None and q is not None) else 0
                else:
                    v = it.get(key)
                    if key in ("qty", "unit_price") and v is not None:
                        v = int(v) if float(v).is_integer() else float(v)
                    bk.set(a, value=v) if v not in (None, "") else bk.clear(a)
        if b.get("subtotal"):
            ac, fr = b["amount"], b["first_row"]
            bk.set(b["subtotal"], formula=f"SUM({ac}{fr}:{ac}{fr + n - 1})", cached=sub)
            sub_cached[b["subtotal"]] = sub
    # ---- 合計
    f = F.get("total")
    total = sum(sub_cached.values()) if sub_cached else sum(int(round(float(i.get("amount") or 0))) for i in items)
    if f:
        for a in f["cells"]:
            if f.get("formula"):
                bk.set(a, formula=f["formula"], cached=total)
            else:
                bk.set(a, value=total)
    # ---- 2枚目まで使う時は印刷範囲を広げる(型の改ページは1枚目と2枚目の間に入っている)
    bl = mp.get("blocks") or []
    if len(bl) > 1 and len(items) > int(bl[0]["rows"]):
        last = max(column_index_from_string(v) for b in bl for k, v in b.items() if k in ("drawing_no", "part_name", "qty", "unit_price", "amount", "remark", "no") and isinstance(v, str))
        last = max(last, max(column_index_from_string(coordinate_from_string(a)[0]) for f2 in F.values() for a in f2.get("cells", [])))
        mx = max(int(b["first_row"]) + int(b["rows"]) + 2 for b in bl)
        bk.print_area(f"$A$1:${get_column_letter(last)}${mx}")
    return bk.full_calc().save()


def capacity(mp: dict) -> int:
    return sum(int(b.get("rows") or 0) for b in (mp.get("blocks") or []))


# ---------------------------------------------------------------- フォーマットの登録・一覧
def _dir(fid: str) -> Path:
    d = (FORMS / fid).resolve()
    if FORMS.resolve() not in d.parents:
        raise ValueError("フォーマットの場所が正しくありません")
    return d


def _meta(d: Path) -> dict:
    try:
        return yaml.safe_load((d / "meta.yaml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}


def _wmeta(d: Path, m: dict):
    (d / "meta.yaml").write_text(yaml.safe_dump(m, allow_unicode=True, sort_keys=False), encoding="utf-8")


def load_mapping(fid: str) -> dict:
    try:
        return yaml.safe_load((_dir(fid) / "mapping.yaml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}


def _write_mapping(d: Path, mp: dict):
    head = ("# 見積書の割り振り(どのセルに何を入れるか)。解析ボタンか解析AIが作る。手で直してもよい(直したら『確認』を押す)\n"
            "# fields = 1つの欄(cells=入れるセル。1枚目・2枚目の両方を並べる / template={value}の形 / formula=計算式 / format=date)\n"
            "# blocks = 明細の表(列の記号・first_row=最初の行・rows=行数・subtotal=小計のセル)。詳しくは docs/見積書フォーマット_解析AI手順書.md\n")
    mp = {k: v for k, v in mp.items() if k != "warnings"}
    (d / "mapping.yaml").write_text(head + yaml.safe_dump(mp, allow_unicode=True, sort_keys=False), encoding="utf-8")


_FORMS_CACHE: dict = {}


def _form_sig(d: Path) -> tuple:
    sig = []
    for n in ("meta.yaml", "mapping.yaml", "見積書の型.xlsx"):
        try:
            st = (d / n).stat()
            sig.append((n, st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append((n, None))
    return tuple(sig)


def resume_ai_requests() -> list:
    """起動した時: 前の版で「解析AIに頼む」を押したまま(依頼文だけ作って人が貼り付ける形)で、まだ直す所があるフォーマットを
    解析AIに自動で頼む(2026-12-21 ユーザー指示「全自動で」)。前に作業中のまま止まった物(アプリの再起動など)も頼み直す"""
    out = []
    for f in list_forms():
        a = f.get("ai") or {}
        if f["warnings"] and a.get("requested_at") and a.get("state") in (None, "running", "retry") and not f.get("ai_running"):
            try:
                r = ai_request(f["id"], auto=True)
                out.append(f["name"])
                print(f"見積書フォーマット「{f['name']}」: 頼んだままの解析を解析AIに自動で頼みました: {r.get('message')}")
            except Exception as ex:  # noqa: BLE001
                print(f"見積書フォーマット「{f['name']}」の解析を解析AIに頼めませんでした(設定 → 見積書 で確認): {ex}")
    return out


def _ai_running(fid: str) -> bool:
    try:
        from . import agent_runner
        return agent_runner.task_running(f"qform:{fid}")
    except Exception:  # noqa: BLE001
        return False


def list_forms() -> list:
    """登録済みのフォーマット。型の検査(Excelを開く)は、ファイルが変わった時だけやり直す"""
    out = []
    if FORMS.exists():
        for d in sorted(FORMS.iterdir()):
            if d.is_dir() and (d / "meta.yaml").exists():
                m = _meta(d)
                mp = load_mapping(d.name)
                tpl = d / "見積書の型.xlsx"
                sig = _form_sig(d)
                hit = _FORMS_CACHE.get(str(d))
                if hit and hit[0] == sig:
                    warns = hit[1]
                else:
                    warns = check_mapping(mp, tpl.read_bytes()) if mp and tpl.exists() else ["割り振りがまだありません(解析を押してください)"]
                    _FORMS_CACHE[str(d)] = (sig, warns)
                out.append({"id": d.name, "name": m.get("name") or d.name, "created": m.get("created"), "default": bool(m.get("default")),
                            "original": m.get("original"), "notes": m.get("notes") or [], "warnings": warns, "capacity": capacity(mp) if mp else 0,
                            "ready": bool(mp) and not warns, "ai": m.get("ai"), "ai_running": _ai_running(d.name), "folder": str(d),
                            "quote_no_example": f"{quote_prefix(d.name)}_{date.today():%Y%m%d}-01"})
    return out


def register(name: str, filename: str, data: bytes) -> dict:
    ext = Path(filename).suffix.lower()
    if ext not in (".xlsx", ".xlsm"):
        raise ValueError("見積書のひな形は Excel(.xlsx / .xlsm)を選んでください")
    try:
        import openpyxl
        openpyxl.load_workbook(io.BytesIO(data))
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"Excelとして開けませんでした: {e}") from e
    with _LOCK:
        FORMS.mkdir(parents=True, exist_ok=True)
        base = safe_name(name or Path(filename).stem)
        fid, k = base, 2
        while (FORMS / fid).exists():
            fid, k = f"{base}_{k}", k + 1
        d = FORMS / fid
        d.mkdir()
        (d / f"原本{ext}").write_bytes(data)
        first = not any(x for x in list_forms())
        mp = analyze(data)
        tpl, notes = make_template(data, mp)
        (d / "見積書の型.xlsx").write_bytes(tpl)
        _write_mapping(d, mp)
        _wmeta(d, {"name": name or Path(filename).stem, "created": datetime.now().isoformat(timespec="seconds"), "original": f"原本{ext}",
                   "source_name": filename, "default": first, "notes": notes})
    ai = None
    if mp.get("warnings"):                              # 自動の解析で直す所が出たら、そのまま解析AIに頼む(2026-12-21 ユーザー指示「全自動で」)
        try:
            ai = ai_request(fid, auto=True)
        except Exception as ex:  # noqa: BLE001
            ai = {"started": False, "message": f"解析AIに頼めませんでした: {ex}"}
    return {"id": fid, "warnings": mp.get("warnings") or [], "notes": notes, "ai": ai}


FIELD_ADD = ["customer", "contact", "staff", "quote_no", "quote_date", "output_date", "title", "total", "delivery", "place", "terms", "validity",
             "company_tel", "company_fax", "company_address"]


def edit_cell(fid: str, addr: str, remove: Optional[str] = None, add: Optional[str] = None) -> dict:
    """型のプレビューで、入れる場所を外す(remove=f:<項目> か b:<明細番号>:<列>)/ 項目を入れる場所を足す(add=項目キー)。移動 = 外して足す"""
    d = _dir(fid)
    mp = load_mapping(fid)
    F = mp.setdefault("fields", {})
    if remove:
        parts = remove.split(":")
        if parts[0] == "f":
            f = F.get(parts[1])
            if f and addr in f.get("cells", []):
                f["cells"].remove(addr)
                if not f["cells"]:
                    F.pop(parts[1])
        elif parts[0] == "b":
            b = (mp.get("blocks") or [])[int(parts[1])]
            if parts[2] in ("no",) or parts[2] in b:
                b.pop(parts[2], None)
    if add:
        if add not in FIELD_ADD:
            raise ValueError("その項目は入れられません")
        f = F.setdefault(add, {"cells": []})
        if addr not in f["cells"]:
            f["cells"].append(addr)
        if add in ("quote_date", "output_date"):
            f["format"] = "date"
        if add.startswith("company_") and "template" not in f:
            f["template"] = {"company_tel": "TEL {value}", "company_fax": "FAX {value}"}.get(add, "{value}")
    _write_mapping(d, mp)
    return {"ok": True}


def reanalyze(fid: str) -> dict:
    """『見積書の型.xlsx』を調べ直す(セルを足す・消す・動かした時)。割り振りだけ作り直す"""
    d = _dir(fid)
    tpl = (d / "見積書の型.xlsx").read_bytes()
    mp = analyze(tpl)
    _write_mapping(d, mp)
    return {"warnings": mp.get("warnings") or []}


def delete_form(fid: str):
    d = _dir(fid)
    if d.exists():
        shutil.rmtree(d)


def set_default(fid: str):
    for f in list_forms():
        d = _dir(f["id"])
        m = _meta(d)
        m["default"] = f["id"] == fid
        _wmeta(d, m)


def rename_form(fid: str, name: str):
    d = _dir(fid)
    m = _meta(d)
    m["name"] = name.strip() or m.get("name")
    _wmeta(d, m)


def default_form() -> Optional[str]:
    fs = [f for f in list_forms() if f["ready"]]
    return next((f["id"] for f in fs if f["default"]), fs[0]["id"] if fs else None)


AI_TRIES = 2          # 解析AIが直し切れなかった時に、残った「直す所」を渡してもう一度頼む回数(合計)


def ai_request(fid: str, auto: bool = False, attempt: int = 1) -> dict:
    """解析AI(OpenCode)に見積書フォーマットの解析を頼む。依頼文をフォーマットのフォルダに書いて、アプリが解析AIを起動する。
    終わったら割り振りを検査し直して画面に反映する。直す所が残れば、それを渡してもう一度だけ頼む(2026-12-21 ユーザー指示「全自動で」)"""
    from . import agent_runner
    d = _dir(fid)
    m = _meta(d)
    rel = d.relative_to(BASE).as_posix()
    _FORMS_CACHE.pop(str(d), None)
    cur = next((f for f in list_forms() if f["id"] == fid), None)
    warns = (cur or {}).get("warnings") or []
    txt = (f"# 見積書フォーマットの解析依頼\n\n"
           f"- フォーマット名: {m.get('name')}\n- フォルダ: `{rel}`\n- 原本: `{rel}/{m.get('original')}`(ユーザーが渡したExcel。変更しない)\n"
           f"- 依頼: {datetime.now():%Y-%m-%d %H:%M}(見積アプリが自動で頼んだ。{attempt}回目)\n\n"
           "## やること\n"
           "`【6】DATA/docs/見積書フォーマット_解析AI手順書.md` の手順だけを実行する。\n"
           f"1. 原本を読み、図面の見積を入れる欄(宛先・担当・見積番号・日付・条件・タイトル・合計・明細の表・小計)を決める\n"
           f"2. `{rel}/見積書の型.xlsx` を、原本から作り直す(マクロを外す・合計や小計の計算を直す。レイアウトは変えない)\n"
           f"3. `{rel}/mapping.yaml` を手順書の形で書く\n"
           f"4. `python 【6】DATA/run.py qform-check {rel}` で検査し、エラーが無くなるまで直す\n"
           "5. 原本に計算エラーなどが有れば、直した内容を `meta.yaml` の `notes:` に1行ずつ書く\n"
           "6. 終わったら作業をやめる(ほかの作業はしない)\n")
    if warns:
        txt += "\n## 今、見積アプリの検査で出ている「直す所」\n" + "".join(f"- {w}\n" for w in warns)
    (d / "解析依頼.md").write_text(txt, encoding="utf-8")
    msg = (f"【6】DATA/docs/見積書フォーマット_解析AI手順書.md の手順で、{rel}/解析依頼.md の依頼だけを実行してください"
           "(フォルダ名は先頭の【4】【6】も含めます)。終わったら作業をやめてください。")

    def _done(rc, log, stopped):
        with _LOCK:
            if not d.exists():
                return                                  # 途中でフォーマットが消された
            _FORMS_CACHE.pop(str(d), None)
            f = next((x for x in list_forms() if x["id"] == fid), None)
            w = (f or {}).get("warnings") or []
            m2 = _meta(d)                               # 解析AIが notes を書き足しているので読み直してから書く
            ai = dict(m2.get("ai") or {})
            ai.update(ended_at=datetime.now().isoformat(timespec="seconds"), log=log, returncode=rc)
            if not w:
                ai.update(state="ok", message="解析AIが割り振りを作りました。このまま使えます")
                print(f"見積書フォーマット「{m2.get('name')}」: 解析AIが割り振りを作りました(使えます)")
            elif attempt < AI_TRIES and not stopped:
                ai.update(state="retry", message=f"直す所が {len(w)} 件残ったので、もう一度頼みます")
            else:
                ai.update(state="ng", message=f"解析AIでも直し切れませんでした({len(w)}件)。「型のプレビュー」で入る場所を直すか、ひな形を確認してください"
                          + (f"。{stopped}" if stopped else ""))
                print(f"見積書フォーマット「{m2.get('name')}」: 解析AIでも直す所が残りました({len(w)}件)。設定 → 見積書 で確認してください")
            m2["ai"] = ai
            _wmeta(d, m2)
        if ai["state"] == "retry":
            ai_request(fid, auto=True, attempt=attempt + 1)

    if agent_runner.task_running(f"qform:{fid}"):
        return {"path": str(d / "解析依頼.md"), "folder": str(d), "started": False, "running": True,
                "message": "このフォーマットは解析AIが作業中です(終わると自動で反映します)"}
    with _LOCK:                                         # 先に「作業中」にしておく(すぐ終わった時に、終わった結果を上書きしないように)
        m = _meta(d)
        m["ai"] = {"state": "running", "requested_at": datetime.now().isoformat(timespec="seconds"), "attempt": attempt, "auto": auto,
                   "message": f"解析AIが作業中です({attempt}回目)。終わると自動で反映します"}
        _wmeta(d, m)
    r = agent_runner.run_task(f"qform:{fid}", msg, _done)
    if not r.get("started") and not r.get("running"):
        with _LOCK:
            m = _meta(d)
            m["ai"] = {"state": "ng", "requested_at": datetime.now().isoformat(timespec="seconds"), "message": r.get("message")}
            _wmeta(d, m)
    return {"path": str(d / "解析依頼.md"), "folder": str(d), **r}


# ---------------------------------------------------------------- プレビュー(ブラウザで見るHTML)
def preview_html(xlsx: bytes, mp: Optional[dict] = None, sheet: Optional[str] = None) -> str:
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(xlsx), data_only=True)
    ws = wb[sheet] if sheet and sheet in wb.sheetnames else (wb[mp["sheet"]] if mp and mp.get("sheet") in wb.sheetnames else wb.worksheets[0])
    marks, keys = {}, {}
    if mp:
        for k, f in (mp.get("fields") or {}).items():
            for a in f.get("cells") or []:
                marks[a] = FIELD_LABEL.get(k, k)
                keys[a] = "f:" + k
        for i, b in enumerate(mp.get("blocks") or [], 1):
            for key in ("drawing_no", "part_name", "qty", "unit_price", "amount", "remark"):
                if b.get(key):
                    for r in range(int(b["first_row"]), int(b["first_row"]) + int(b["rows"])):
                        marks[f"{b[key]}{r}"] = f"明細{i}:{key}"
                        keys[f"{b[key]}{r}"] = f"b:{i - 1}:{key}"
            if b.get("subtotal"):
                marks[b["subtotal"]] = "小計"
                keys[b["subtotal"]] = f"b:{i - 1}:subtotal"
    maxr = min(ws.max_row, 150)
    maxc = min(ws.max_column, 40)
    merged = {}
    covered = set()
    for mr in ws.merged_cells.ranges:
        merged[(mr.min_row, mr.min_col)] = mr
        for r in range(mr.min_row, mr.max_row + 1):
            for c in range(mr.min_col, mr.max_col + 1):
                if (r, c) != (mr.min_row, mr.min_col):
                    covered.add((r, c))
    def colw(c):
        d = ws.column_dimensions.get(get_column_letter(c))
        return int(((d.width if d and d.width else 8.43) * 7 + 5) * 0.8)
    def rowh(r):
        d = ws.row_dimensions.get(r)
        return int(((d.height if d and d.height else 15)) * 1.33 * 0.8)
    def edge(s):
        return {"thin": "1px solid #000", "medium": "2px solid #000", "thick": "3px solid #000", "hair": "1px dotted #888", "dotted": "1px dotted #000",
                "dashed": "1px dashed #000", "double": "3px double #000"}.get(s or "", "")
    def show(cell):
        v = cell.value
        if v is None:
            return ""
        nf = cell.number_format or ""
        if isinstance(v, (datetime, date)):
            return v.strftime("%Y/%m/%d")
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            if "#,##0" in nf or "¥" in nf:
                s = f"{int(round(v)):,}"
                return ("¥" if "¥" in nf else "") + s
            return f"{v:g}"
        return str(v)
    out = ['<table class="qx" style="border-collapse:collapse;table-layout:fixed;background:#fff;color:#000"><colgroup>']
    out += [f'<col style="width:{colw(c)}px">' for c in range(1, maxc + 1)]
    out.append("</colgroup>")
    for r in range(1, maxr + 1):
        out.append(f'<tr style="height:{rowh(r)}px">')
        for c in range(1, maxc + 1):
            if (r, c) in covered:
                continue
            cell = ws.cell(r, c)
            mr = merged.get((r, c))
            span = (f' colspan="{mr.max_col - mr.min_col + 1}" rowspan="{mr.max_row - mr.min_row + 1}"' if mr else "")
            f = cell.font
            sz = max(6, int((f.sz or 11) * 0.8 * 0.9))
            al = cell.alignment
            ha = {"center": "center", "right": "right", "left": "left", "centerContinuous": "center"}.get(al.horizontal or "", "right" if isinstance(cell.value, (int, float)) else "left")
            va = {"center": "middle", "top": "top", "bottom": "bottom"}.get(al.vertical or "", "middle")
            b = cell.border
            st = [f"font-size:{sz}px", f"text-align:{ha}", f"vertical-align:{va}", "overflow:hidden", "white-space:nowrap" if not al.wrap_text else "white-space:normal", "padding:0 2px"]
            if f.b:
                st.append("font-weight:700")
            for side, nm in (("left", "left"), ("right", "right"), ("top", "top"), ("bottom", "bottom")):
                e = edge(getattr(getattr(b, side), "style", None))
                if e:
                    st.append(f"border-{nm}:{e}")
            a = cell.coordinate
            if a in marks:
                st.append("background:#fff6c8;outline:1px dashed #d08a00;outline-offset:-1px")
            tip = f' title="{html.escape(a + " : " + marks[a])}"' if a in marks else ""
            dk = f' data-a="{a}" data-k="{keys[a]}"' if a in keys else (f' data-a="{a}"' if mp else "")
            out.append(f'<td{span}{tip}{dk} style="{";".join(st)}">{html.escape(show(cell))}</td>')
        out.append("</tr>")
    out.append("</table>")
    return "".join(out)


# ---------------------------------------------------------------- 担当の自動入力(客先ごとに「最後に使った担当」)
LAST_CONTACT = DATA / "db" / "last_contact.json"
_LC_CACHE: dict = {"mt": None, "d": {}}


def _lc() -> dict:
    from . import fresh
    mt = fresh.mtime_ns(LAST_CONTACT)
    if mt is None:
        return {}
    if _LC_CACHE["mt"] != mt:
        try:
            _LC_CACHE.update(mt=mt, d=json.loads(LAST_CONTACT.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            _LC_CACHE.update(mt=mt, d={})
    return _LC_CACHE["d"]


def _lc_key(customer) -> str:
    """客先の表記ゆれをそろえた鍵。一覧の全行で呼ぶので、重い名前照合はしない(株式会社などを除いた名前だけ)"""
    from .customers import norm
    return norm(customer)


def last_contact(customer) -> Optional[str]:
    """その客先で最後に入れた(出力した)担当。無ければ None"""
    return (_lc().get(_lc_key(customer)) or {}).get("name") if customer else None


def remember_contact(customer, contact):
    """人が担当を入れた・見積書を出した時に呼ぶ。担当の変更はよくあるので、最後に使った物で上書きする"""
    if not customer or not str(contact or "").strip():
        return
    with _LOCK:
        d = dict(_lc())
        d[_lc_key(customer)] = {"name": str(contact).strip(), "at": datetime.now().isoformat(timespec="seconds"), "customer": customer}
        LAST_CONTACT.parent.mkdir(parents=True, exist_ok=True)
        LAST_CONTACT.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        _LC_CACHE["mt"] = None
        from . import fresh
        fresh.forget(LAST_CONTACT)


# ---------------------------------------------------------------- 客先(db/customer_info.yaml)
INFO_KEYS = ["honorific", "staffs", "delivery", "place", "terms", "validity", "title", "format", "note"]


def _load_info() -> dict:
    try:
        return (yaml.safe_load(CUST_INFO.read_text(encoding="utf-8")) or {}).get("customers") or {}
    except (OSError, yaml.YAMLError):
        return {}


def _save_info(d: dict):
    CUST_INFO.parent.mkdir(parents=True, exist_ok=True)
    CUST_INFO.write_text("# 客先ごとの見積書の情報(アプリの 設定 → 客先 から保存)。客先の名前・別名は db/customers.yaml\n"
                         + yaml.safe_dump({"customers": d}, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _master_names() -> dict:
    """customers.yaml の 正式名 → 別名"""
    try:
        from .customers import FILE as _CF
        d = yaml.safe_load(_CF.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        d = {}
    return {c.get("name"): list(c.get("aliases") or []) for c in d.get("customers") or [] if c.get("name")}


def find_customer(name: Optional[str]) -> Optional[str]:
    """表記の違いを許して 正式名 を返す(無ければ None)"""
    from .customers import norm
    if not name:
        return None
    want = norm(name)
    names = _master_names()
    for k in list(names) + list(_load_info()):
        if norm(k) == want:
            return k
    for k, als in names.items():
        if any(norm(a) == want for a in als):
            return k
    return None


def customers_list(counts: Optional[dict] = None) -> list:
    info = _load_info()
    names = _master_names()
    out = []
    for n in list(dict.fromkeys(list(names) + list(info))):
        i = info.get(n) or {}
        out.append({"name": n, "aliases": names.get(n, []), **{k: i.get(k) for k in INFO_KEYS},
                    "staffs": i.get("staffs") or [], "count": (counts or {}).get(n, 0)})
    return out


def customer_save(name: str, data: dict, rename_from: Optional[str] = None) -> dict:
    name = (name or "").strip()
    if not name:
        raise ValueError("客先名を入れてください")
    with _LOCK:
        info = _load_info()
        if rename_from and rename_from != name and rename_from in info:
            info[name] = info.pop(rename_from)
        cur = info.get(name) or {}
        for k in INFO_KEYS:
            if k in data:
                v = data[k]
                if k == "staffs":
                    v = [s.strip() for s in (v if isinstance(v, list) else re.split(r"[;；\n]", str(v or ""))) if s and s.strip()]
                else:
                    v = (str(v).strip() if v is not None else "") or None
                cur[k] = v
        info[name] = {k: v for k, v in cur.items() if v not in (None, "", [])}
        _save_info(info)
    try:
        from .customers import register as _reg
        _reg({name: set(data.get("aliases") or [])})
    except Exception:  # noqa: BLE001
        pass
    return {"name": name}


def customer_delete(name: str):
    with _LOCK:
        info = _load_info()
        info.pop(name, None)
        _save_info(info)


CSV_HEAD = ["客先名", "敬称", "担当者(複数は ; で区切る)", "受渡期日", "受渡場所", "取引方法", "有効期限", "見積りタイトルの既定", "見積書フォーマット名", "備考", "別名(複数は ; で区切る)"]


def customers_csv() -> str:
    import csv
    s = io.StringIO()
    w = csv.writer(s, lineterminator="\r\n")
    w.writerow(CSV_HEAD)
    for c in customers_list():
        w.writerow([c["name"], c.get("honorific") or "", ";".join(c.get("staffs") or []), c.get("delivery") or "", c.get("place") or "", c.get("terms") or "",
                    c.get("validity") or "", c.get("title") or "", _form_name(c.get("format")) or "", c.get("note") or "", ";".join(c.get("aliases") or [])])
    return s.getvalue()


def csv_template() -> str:
    import csv
    s = io.StringIO()
    w = csv.writer(s, lineterminator="\r\n")
    w.writerow(CSV_HEAD)
    w.writerow(["株式会社サンプル", "御中", "山田;鈴木", "打合せにより", "御社指定場所にて", "貴社お取引に準ずる", "1ヶ月", "", "", "", "サンプル;SAMPLE"])
    return s.getvalue()


def customers_xlsx(template: bool = False) -> bytes:
    """客先一覧のExcel(素人でも Excel でそのまま開いて直せる)。template=True は見本1行だけのひな形"""
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "客先一覧"
    ws.append(CSV_HEAD)
    if template:
        ws.append(["株式会社サンプル", "御中", "山田;鈴木", "打合せにより", "御社指定場所にて", "貴社お取引に準ずる", "1ヶ月", "", "", "", "サンプル;SAMPLE"])
    else:
        for c in customers_list():
            ws.append([c["name"], c.get("honorific") or "", ";".join(c.get("staffs") or []), c.get("delivery") or "", c.get("place") or "", c.get("terms") or "",
                       c.get("validity") or "", c.get("title") or "", _form_name(c.get("format")) or "", c.get("note") or "", ";".join(c.get("aliases") or [])])
    for i, w in enumerate([30, 8, 22, 18, 20, 20, 12, 22, 22, 24, 30], 1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="2F5597")
        c.alignment = Alignment(wrap_text=True, vertical="center")
    ws.row_dimensions[1].height = 32
    ws.freeze_panes = "B2"
    names = [f["name"] for f in list_forms()]
    if names:
        dv = DataValidation(type="list", formula1='"' + ",".join(n.replace('"', "") for n in names)[:250] + '"', allow_blank=True)
        ws.add_data_validation(dv)
        dv.add("I2:I2000")
    n = wb.create_sheet("書き方")
    for line in ["1行目の見出しは変えないでください(列の順番は入れ替えてもかまいません)。",
                 "客先名が同じ(別名も同じとみなす)行は上書き、無ければ新しく登録します。空欄の項目は、その項目だけ変えません。",
                 "担当者・別名を複数入れるときは ; (セミコロン)で区切ります。",
                 "見積書フォーマット名は、設定 → 見積書 に登録した名前を選びます(空欄 = 既定のフォーマット)。",
                 "保存したら、設定 → 客先 →「Excelで一括登録」でこのファイルを選びます。"]:
        n.append([line])
    n.column_dimensions["A"].width = 100
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def customers_import_xlsx(data: bytes) -> dict:
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"Excelとして開けませんでした: {e}") from e
    ws = wb["客先一覧"] if "客先一覧" in wb.sheetnames else wb.worksheets[0]
    rows = [["" if v is None else str(v).strip() for v in r] for r in ws.iter_rows(values_only=True)]
    return _import_rows(rows)


def _form_name(fid) -> str:
    if not fid:
        return ""
    return next((f["name"] for f in list_forms() if f["id"] == fid), "")


def _form_id(name: str) -> Optional[str]:
    if not name:
        return None
    fs = list_forms()
    n = _n(name)
    return next((f["id"] for f in fs if _n(f["name"]) == n or _n(f["id"]) == n), None)


def customers_import(text: str) -> dict:
    """CSV(見出し行つき)を一括で登録。同じ客先(別名も同じとみなす)は上書き、無ければ新規。戻り値: 件数と、読めなかった行"""
    import csv
    text = text.lstrip("\ufeff")
    return _import_rows(list(csv.reader(io.StringIO(text))))


def _import_rows(rows: list) -> dict:
    if not rows:
        raise ValueError("表が空です")
    head = [_n(h) for h in rows[0]]
    def col(*keys):
        for k in keys:
            for i, h in enumerate(head):
                if k in h:
                    return i
        return None
    ix = {"name": col("客先名", "客先", "会社"), "hon": col("敬称"), "staff": col("担当"), "delivery": col("受渡期日", "納期"), "place": col("受渡場所"),
          "terms": col("取引方法", "支払"), "validity": col("有効期限"), "title": col("タイトル"), "format": col("フォーマット"), "note": col("備考"), "alias": col("別名")}
    if ix["name"] is None:
        raise ValueError("見出し行に『客先名』の列が必要です(アプリの『CSVのひな形』を使うと間違えません)")
    def g(r, k):
        i = ix[k]
        return r[i].strip() if i is not None and i < len(r) else ""
    added = updated = 0
    bad = []
    for n, r in enumerate(rows[1:], 2):
        if not any(x.strip() for x in r):
            continue
        name = g(r, "name")
        if not name:
            bad.append(f"{n}行目: 客先名が空です")
            continue
        fid = None
        if g(r, "format"):
            fid = _form_id(g(r, "format"))
            if not fid:
                bad.append(f"{n}行目({name}): 見積書フォーマット『{g(r, 'format')}』が登録されていません(その欄だけ空にして登録しました)")
        exist = find_customer(name)
        als = [a for a in re.split(r"[;；]", g(r, "alias")) if a.strip()]
        customer_save(exist or name, {"honorific": g(r, "hon"), "staffs": g(r, "staff"), "delivery": g(r, "delivery"), "place": g(r, "place"),
                                      "terms": g(r, "terms"), "validity": g(r, "validity"), "title": g(r, "title"), "format": fid, "note": g(r, "note"), "aliases": als})
        updated += 1 if exist else 0
        added += 0 if exist else 1
    return {"added": added, "updated": updated, "problems": bad}


# ---------------------------------------------------------------- 見積番号・履歴
def _history() -> list:
    try:
        return [json.loads(x) for x in HISTORY.read_text(encoding="utf-8").splitlines() if x.strip()]
    except OSError:
        return []


def history(limit: int = 100) -> list:
    return list(reversed(_history()))[:limit]


def _log(rec: dict):
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    with HISTORY.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def quote_prefix(fid: str) -> str:
    """見積番号の頭 = 登録した見積書のひな形(Excel)のファイル名(2026-12-21 ユーザー指示。客先名などを固定で入れない汎用の形)"""
    try:
        m = _meta(_dir(fid))
    except Exception:  # noqa: BLE001
        m = {}
    src = Path(str(m.get("source_name") or "")).stem or str(m.get("name") or fid)
    return safe_name(src, 30).replace(" ", "_")


def next_quote_no(prefix: str, today: date) -> str:
    """見積番号 = <ひな形のファイル名>_<年月日>-<その日の通し番号>(2026-12-21 ユーザー指示。通し番号はどのひな形・客先でもその日で1から)"""
    day = f"{today:%Y%m%d}"
    pat = re.compile(r"_" + day + r"-(\d+)$")
    nums = [int(m.group(1)) for h in _history() if (m := pat.search(str(h.get("quote_no") or "")))]
    if QUOTE_OUT.exists():
        nums += [int(m.group(1)) for p in QUOTE_OUT.glob(f"*_{day}-*") if (m := re.search(r"_" + day + r"-(\d+)", p.name))]
    return f"{prefix}_{day}-{(max(nums) + 1 if nums else 1):02d}"


# ---------------------------------------------------------------- 計画(どの図面を何通にするか)と出力
def own_staff() -> dict:
    """自社の担当者 {"staffs": [...], "last": 最後に選んだ人}"""
    try:
        d = json.loads(OWN_STAFF.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    st = [str(x).strip() for x in (d.get("staffs") or []) if str(x).strip()]
    return {"staffs": st, "last": d.get("last") if d.get("last") in st else (st[0] if len(st) == 1 else "")}


def own_staff_save(staffs: list, last: Optional[str] = None) -> dict:
    cur = own_staff()
    st = list(dict.fromkeys(str(x).strip() for x in (staffs if staffs is not None else cur["staffs"]) if str(x).strip()))[:50]
    lt = cur["last"] if last is None else str(last or "").strip()
    OWN_STAFF.parent.mkdir(parents=True, exist_ok=True)
    OWN_STAFF.write_text(json.dumps({"staffs": st, "last": lt if lt in st else ""}, ensure_ascii=False, indent=1), encoding="utf-8")
    return own_staff()


def _company() -> dict:
    from . import company
    return company.load()


def _honor(name: str, default: str) -> str:
    return name if re.search(r"(様|殿|さん|御中|先生)$", name) else (name + default)


def _line(rec: dict) -> dict:
    return {"id": rec["id"], "drawing_no": rec.get("drawing_no") or "", "part_name": (rec.get("part_name") or "") + (f"(部分: {rec['partial']['name']})" if rec.get("partial") else ""), "qty": rec.get("qty") or 1,
            "unit_price": rec.get("unit_price"), "amount": rec.get("amount"), "remark": rec.get("remark") or ""}


def plan(rows: list, over: Optional[dict] = None) -> dict:
    """選んだ図面(一覧の行 = store.summary)から、見積書を何通・どの宛先で作るかを決める。
    over = {グループキー: {customer, contact, format}} 画面で直した宛先。戻り値の ready=true なら確認なしでそのまま出力できる"""
    over = over or {}
    own = own_staff()
    info = _load_info()
    forms = {f["id"]: f for f in list_forms()}
    dflt = default_form()
    groups = {}
    skipped = []
    for r in rows:
        if r.get("unit_price") is None:
            skipped.append(r)
        key = (r.get("customer") or "", r.get("contact") or r.get("contact_auto") or "")   # 担当が空なら、その客先で最後に使った担当
        groups.setdefault(key, []).append(r)
    out = []
    for (cust, contact), rs in groups.items():
        gk = f"{cust}||{contact}"
        o = over.get(gk) or {}
        cust2 = (o.get("customer") if o.get("customer") is not None else cust) or ""
        contact2 = (o.get("contact") if o.get("contact") is not None else contact) or ""
        master = find_customer(cust2)
        ci = info.get(master or "", {}) if master else {}
        fid = o.get("format") or ci.get("format") or dflt
        if fid and fid not in forms:
            fid = dflt
        staffs = ci.get("staffs") or []
        if not contact2 and cust2:
            contact2 = last_contact(cust2) or ""
        if not contact2 and staffs and len(staffs) == 1:
            contact2 = staffs[0]
        problems = []
        if not cust2:
            problems.append("客先が決まっていません")
        if not fid:
            problems.append("見積書フォーマットが登録されていません(設定 → 見積書)")
        elif not forms[fid]["ready"]:
            problems.append("見積書フォーマットの割り振りに直す所があります(設定 → 見積書)")
        notes = []
        if cust2 and not master:
            notes.append("客先設定に無い客先です(宛先だけ入れます。受渡期日などの既定は空欄)")
        n_np = sum(1 for x in rs if x.get("unit_price") is None)
        if n_np:
            notes.append(f"単価が決まっていない図面 {n_np} 件は、単価と金額を空欄にします")
        cap = forms[fid]["capacity"] if fid in forms else 0
        # 宛先(見積書に出す文字)・タイトルは出力の画面で直せる(2026-12-21 ユーザー指示)。タイトルは 自動(図番)/ 分類 / 入力 から選ぶ
        hon = ci.get("honorific") or "御中"
        line_auto = (_honor(cust2, " " + hon) if hon else cust2) if cust2 else ""
        cats = list(dict.fromkeys(str(x.get("category") or "").strip() for x in rs if str(x.get("category") or "").strip()))
        t_cat = "・".join(cats[:3]) + (" 他" if len(cats) > 3 else "")
        t_auto = ci.get("title") or _auto_title(rs)
        mode = o.get("title_mode") or "auto"
        title = o.get("title") if (mode == "custom" and o.get("title") is not None) else (t_cat if mode == "category" else t_auto)
        staff = o.get("staff") if o.get("staff") is not None else ""   # 自社の担当者の既定は PC ごと(画面側で選ぶ。ほかの PC に影響させない)
        line = o.get("customer_line") if o.get("customer_line") not in (None, "") else line_auto
        out.append({"key": gk, "customer": cust2, "contact": contact2, "staff": staff, "format": fid, "format_name": forms[fid]["name"] if fid in forms else None,
                    "master": master, "count": len(rs), "ids": [x["id"] for x in rs], "problems": problems, "notes": notes, "capacity": cap,
                    "files": (-(-len(rs) // cap) if cap else 1), "staffs": staffs,
                    "customer_line": line, "customer_line_auto": line_auto, "title": title or "", "title_mode": mode,
                    "title_auto": t_auto or "", "title_category": t_cat, "categories": cats})
    return {"groups": out, "ready": bool(out) and all(not g["problems"] for g in out), "forms": [{"id": f["id"], "name": f["name"], "ready": f["ready"]} for f in forms.values()],
            "customers": [c["name"] for c in customers_list()], "own_staffs": own["staffs"]}


def _auto_title(rs: list, suffix: str = "加工品") -> str:
    nos = [str(r.get("drawing_no") or "") for r in rs if r.get("drawing_no")]
    if not nos:
        return ""
    heads = {re.split(r"[-_ ]", n)[0] for n in nos}
    return (f"{next(iter(heads))} {suffix}" if len(heads) == 1 else "").strip()


def export(rows: list, over: Optional[dict] = None, today: Optional[date] = None) -> dict:
    """見積書を作って【4】提出用見積もり に保存。戻り値 files=[{name, path}]。1通で足りなければ -1 -2… に分ける"""
    today = today or date.today()
    pl = plan(rows, over)
    bad = [g for g in pl["groups"] if g["problems"]]
    if bad:
        raise ValueError("; ".join(f"{g['customer'] or '(客先なし)'}: {p}" for g in bad for p in g["problems"]))
    co = _company()
    info = _load_info()
    byid = {r["id"]: r for r in rows}
    files, warns = [], []
    QUOTE_OUT.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        for g in pl["groups"]:
            d = _dir(g["format"])
            mp = load_mapping(g["format"])
            tpl = (d / "見積書の型.xlsx").read_bytes()
            cap = capacity(mp)
            rs = [byid[i] for i in g["ids"]]
            rs.sort(key=lambda r: (str(r.get("drawing_no") or ""), str(r.get("part_name") or "")))
            ci = info.get(g["master"] or "", {}) if g["master"] else {}
            dflt = co.get("defaults") or {}
            ctx = {"customer_line": g["customer_line"], "contact_line": _honor(g["contact"], "様") if g["contact"] else "",
                   "delivery": ci.get("delivery") or dflt.get("delivery"), "place": ci.get("place") or dflt.get("place"), "terms": ci.get("terms") or dflt.get("terms"),
                   "validity": ci.get("validity") or dflt.get("validity"), "title": g["title"],
                   # 自社の名前・住所・TEL・FAX はひな形に入っているので書き込まない(2026-12-21 ユーザー指示)。自社の担当者は出す時に選ぶ
                   "staff": g.get("staff") or "", "output_date": today, "quote_date": today}
            if not ci.get("delivery") and not dflt.get("delivery"):
                ctx["delivery"] = None
            chunks = [rs[i:i + cap] for i in range(0, len(rs), cap)] or [[]]
            prefix = quote_prefix(g["format"])
            from .server_id import sid
            for k, ch in enumerate(chunks, 1):
                no = next_quote_no(prefix, today)          # 1通ごとに その日の通し番号(1通に入らず分けた時も別の番号)
                ctx["quote_no"] = no
                data = render(tpl, mp, ctx, [_line(r) for r in ch])
                fn = f"{no}_{safe_name(g['customer'], 24)}_{sid()}"          # ファイル名は見積番号で始め、サーバーの番号で終わる(別のサーバーの【4】とまとめても上書きしない。2026-12-23)
                p = QUOTE_OUT / f"{fn}.xlsx"
                n2 = 2
                while p.exists():
                    p = QUOTE_OUT / f"{fn}_{n2}.xlsx"
                    n2 += 1
                p.write_bytes(data)
                total = sum(int(round(float(r.get("amount") or 0))) for r in ch)
                _log({"at": datetime.now().isoformat(timespec="seconds"), "quote_no": no, "customer": g["customer"], "contact": g["contact"], "staff": g.get("staff") or "", "format": g["format"],
                      "file": p.name, "ids": [r["id"] for r in ch], "count": len(ch), "total": total})
                files.append({"name": p.name, "path": str(p), "customer": g["customer"], "count": len(ch), "total": total, "quote_no": no, "ids": [r["id"] for r in ch]})
            warns += [f"{g['customer']}: {n}" for n in g["notes"]]
            remember_contact(g["customer"], g["contact"])
            if g.get("staff"):
                own_staff_save(None, g["staff"])                # 次は最後に選んだ自社の担当者を最初から選んでおく
    return {"files": files, "warnings": warns}


def make_zip(files: list) -> tuple[str, bytes]:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            z.write(f["path"], f["name"])
    return f"見積書_{datetime.now():%Y%m%d_%H%M%S}.zip", out.getvalue()
