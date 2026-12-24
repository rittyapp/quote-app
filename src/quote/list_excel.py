"""一覧の一括Excel出力(2026-12-22 ユーザー指示)

選んだ図面を、登録したひな形(Excel)の表に1行ずつ書き込んで出す。見積書のフォーマットと同じく、設定の画面でひな形を登録する。
- 登録すると、見出しの文字(図番・品名・材質・白銅・シンクス…)から「どの列に何を入れるか」を決める。違う列は画面で選び直せる
- 表の1行目の書式・計算式を下の行にも使う。表の下に合計などがある時は、足りない行数だけ下へずらす(計算式の範囲も広げる)
- ひな形が1つも無い時は「標準」の形で出す
フォルダ: 【4】提出用見積もり\\一覧Excel\\ひな形\\<名前>\\ (原本.xlsx・meta.yaml)。出したファイルは【4】提出用見積もり\\一覧Excel\\"""
from __future__ import annotations

import copy
import io
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Optional

import yaml
from openpyxl.utils import column_index_from_string, get_column_letter

from .quote_sheet import _LOCK, _N, QUOTE_OUT, Book, _n, _xdump, _xparse, safe_name

OUT = QUOTE_OUT / "一覧Excel"
FORMS = OUT / "ひな形"
STD = "(標準)"

# 項目キー, 画面の名前, 見出しの言葉(上から順に最初に合った項目。_n で空白・全半角・大文字小文字をそろえてから見る)
FIELDS = [
    ("hakudo_note", "白銅 状態", r"白銅.*(状態|備考|結果)"), ("shinx_note", "シンクス 状態", r"シンクス.*(状態|備考|結果)"),
    ("shinx_delivery", "シンクス 納期", r"シンクス.*納期"), ("shinx_spec", "シンクス 加工・寸法", r"シンクス.*(加工|寸法|仕様|条件)"),
    ("hakudo_no", "白銅 見積番号", r"(白銅|hakudo|web見積).*(番号|no\.?$)"), ("shinx_no", "シンクス 見積番号", r"(シンクス|shinx).*(番号|no\.?$)"),
    ("hakudo_yen", "白銅 単価", r"白銅|hakudo"), ("shinx_yen", "シンクス 単価", r"シンクス|shinx"), ("misumi_yen", "ミスミ 単価", r"ミスミ|misumi"),
    ("actual_cost", "実績原価", r"実績原価|買値"), ("actual_sell", "実績売価", r"実績売価|売値"),
    ("drawing_no", "図番", r"図番|図面番号|図面no|部品番号|品番"), ("part_name", "品名", r"品名|名称|部品名"),
    ("category", "分類", r"分類"), ("customer", "客先", r"客先|得意先|お客様|顧客"), ("contact", "担当", r"担当"),
    ("t", "厚さ(T)", r"^(t|厚さ?|板厚)(\(mm\))?$"), ("w", "幅(W)", r"^(w|幅)(\(mm\))?$"), ("l", "長さ(L)", r"^(l|長さ)(\(mm\))?$"), ("dia", "外径", r"^(外径|径|φ|d)(\(mm\))?$"),
    ("material_yen", "材料費", r"材料(費|単価|代|\(円)"), ("grade", "材質", r"材質|材料|material"),
    ("machining_yen", "加工費", r"加工(費|単価|代|\(円)"), ("outsourcing_yen", "処理費", r"処理(費|代)|外注"), ("process", "加工", r"加工"),
    ("size", "サイズ", r"サイズ|寸法|size"), ("heat", "熱処理", r"熱処理"), ("surface", "表面処理", r"表面|処理"),
    ("qty", "数量", r"数量|員数|個数|qty|台数"), ("cost", "見積原価", r"原価"), ("amount", "金額", r"金額|合計|小計"), ("unit_price", "見積売価", r"売価|単価|見積"),
    ("remark", "備考", r"備考|摘要|メモ"), ("input_at", "入力日時", r"入力日|日付|登録日"), ("id", "ページID", r"ページid|^id$"), ("no", "番号(1から)", r"^(no\.?|番号|項番|#|連番)$"),
]
LABEL = {k: v for k, v, _ in FIELDS}
STD_COLS = ["no", "drawing_no", "part_name", "customer", "grade", "size", "qty", "hakudo_yen", "shinx_yen", "misumi_yen", "material_yen", "machining_yen",
            "outsourcing_yen", "cost", "unit_price", "amount", "remark"]


def field_of(text) -> Optional[str]:
    t = _n(text)
    if not t or len(t) > 24:
        return None
    return next((k for k, _, pat in FIELDS if re.search(pat, t)), None)


# ---------------------------------------------------------------- ひな形の解析
def analyze(data: bytes, sheet: Optional[str] = None) -> dict:
    """見出しの行と、列ごとの項目を決める → {sheet, header_row, first_row, cols: {列: 項目}, heads: {列: 見出しの文字}}"""
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data))
    best = None
    for ws in ([wb[sheet]] if sheet else wb.worksheets):
        if ws.sheet_state != "visible":
            continue
        for r in range(1, min(ws.max_row, 60) + 1):
            heads = {get_column_letter(c.column): str(c.value).strip() for c in ws[r] if c.value not in (None, "") and not str(c.value).startswith("=")}
            cols, used = {}, set()
            for a, h in heads.items():
                k = field_of(h)
                if k and k not in used:
                    cols[a] = k
                    used.add(k)
            if len(cols) >= 2 and (best is None or len(cols) > len(best["cols"])):
                last = max([r] + [m.max_row for m in ws.merged_cells.ranges if m.min_row <= r <= m.max_row])      # 見出しが2段に結合されている時
                best = {"sheet": ws.title, "header_row": r, "first_row": last + 1, "cols": cols, "heads": heads}
    if not best:
        raise ValueError("見出しの行が見つかりませんでした。「図番」「品名」「材質」「数量」などの見出しがある表のExcelを選んでください")
    return best


# ---------------------------------------------------------------- 書き込み
_REF = re.compile(r"(?<![A-Za-z0-9_.!])(\$?)([A-Z]{1,3})(\$?)(\d{1,7})(?![\d(A-Za-z_])")


def _shift_refs(f: str, at: int, n: int) -> str:
    """計算式の、at 行以降を指す所を n 行下へ(文字列の中は変えない)"""
    def one(s):
        return _REF.sub(lambda m: f"{m[1]}{m[2]}{m[3]}{int(m[4]) + n if int(m[4]) >= at else m[4]}", s)
    return "".join(p if i % 2 else one(p) for i, p in enumerate(re.split(r'("[^"]*")', f)))


def _copy_formula(f: str, d: int) -> str:
    """1行目の計算式を d 行下の行用に($ の付いた行はそのまま)"""
    def one(s):
        return _REF.sub(lambda m: m[0] if m[3] else f"{m[1]}{m[2]}{int(m[4]) + d}", s)
    return "".join(p if i % 2 else one(p) for i, p in enumerate(re.split(r'("[^"]*")', f)))


def _table_rows(bk: Book, first: int, cols: dict) -> tuple:
    """(表の行数, 下に何かあるか)。見本の値が入った行も表に数える。「計」や、表に無い文字だけの行で終わり"""
    n, last_seen = 0, first - 1
    for row in bk.sd:
        r = int(row.get("r"))
        if r < first:
            continue
        mapped, other, stop = 0, 0, False
        for c in row:
            v = bk.get(c.get("r"))
            if v in (None, ""):
                continue
            col = re.match(r"[A-Z]+", c.get("r")).group(0)
            if str(v).startswith("="):
                stop = stop or bool(re.search(r"\b(SUM|SUBTOTAL)\(", str(v), re.I)) and ":" in str(v) and not re.fullmatch(r"=SUM\([A-Z]+(\d+):[A-Z]+\1\)", str(v), re.I)
                continue
            if re.search(r"計$|^計|total", _n(v)):
                stop = True
            if col in cols:
                mapped += 1
            elif not re.fullmatch(r"-?\d+(\.\d+)?", str(v)):
                other += 1
        if stop or (other and not mapped):
            return max(1, r - first), True
        last_seen = r
        n = r - first + 1
    return max(1, n), False


def _unshare(bk: Book) -> None:
    """下までコピーした計算式(Excel は1つにまとめて保存する)を、セルごとの式に直す"""
    from openpyxl.formula.translate import Translator
    master = {}
    for row in bk.sd:
        for c in row:
            f = c.find(_N + "f")
            if f is None or f.get("t") != "shared":
                continue
            if f.text:
                master[f.get("si")] = (f.text, c.get("r"))
            elif f.get("si") in master:
                t, at = master[f.get("si")]
                f.text = Translator("=" + t, origin=at).translate_formula(c.get("r"))[1:]
            for k in ("t", "si", "ref"):
                f.attrib.pop(k, None)


def _merge_nodes(bk: Book):
    m = bk.root.find(_N + "mergeCells")
    return list(m) if m is not None else []


def _insert_rows(bk: Book, at: int, n: int) -> None:
    """at 行の前に n 行あける(行・結合・計算式・印刷範囲を下へ)"""
    for row in bk.sd:
        r = int(row.get("r"))
        for c in row:
            f = c.find(_N + "f")
            if f is not None and f.text:
                f.text = _shift_refs(f.text, at, n)
            if r >= at:
                c.set("r", re.sub(r"\d+", str(r + n), c.get("r")))
        if r >= at:
            row.set("r", str(r + n))
    for m in _merge_nodes(bk):
        m.set("ref", _shift_refs(m.get("ref"), at, n))
    wb, st = _xparse(bk.parts["xl/workbook.xml"])
    for d in wb.iter(_N + "definedName"):
        if d.text and (bk.sheet_name in d.text):
            head, _, tail = d.text.rpartition("!")
            d.text = f"{head}!{_shift_refs(tail, at, n)}" if head and "," not in d.text else d.text
    bk.parts["xl/workbook.xml"] = _xdump(wb, st)
    dim = bk.root.find(_N + "dimension")
    if dim is not None:
        bk.root.remove(dim)


def render(template: bytes, mp: dict, items: list) -> bytes:
    bk = Book(template).to_xlsx().open_sheet(mp.get("sheet"))
    first, cols = int(mp["first_row"]), {a: k for a, k in (mp.get("cols") or {}).items() if k}
    _unshare(bk)
    cap, below = _table_rows(bk, first, cols)
    need = max(1, len(items))
    if need > cap and below:
        at = first + cap if cap == 1 else first + cap - 1      # 表の中に行を足す(合計の範囲が広がるように、最後の行の前)
        _insert_rows(bk, at, need - cap)
        if cap == 1:                                           # 1行だけの表: 1行目だけを指す範囲を広げる
            for f in bk.root.iter(_N + "f"):
                if f.text:
                    f.text = re.sub(rf"(\$?[A-Z]{{1,3}}\$?){first}:(\$?[A-Z]{{1,3}}\$?){first}(?!\d)", lambda m: f"{m[1]}{first}:{m[2]}{first + need - 1}", f.text)
    base = next((r for r in bk.sd if int(r.get("r")) == first), None)
    style = {re.match(r"[A-Z]+", c.get("r")).group(0): c.get("s") for c in (base if base is not None else []) if c.get("s")}
    forms = {}
    for c in (base if base is not None else []):
        a, v = re.match(r"[A-Z]+", c.get("r")).group(0), bk.get(c.get("r"))
        if str(v or "").startswith("=") and a not in cols:
            forms[a] = str(v)[1:]
    attrs = {k: v for k, v in (base.attrib.items() if base is not None else []) if k in ("ht", "customHeight", "s", "customFormat")}
    merges = [m.get("ref") for m in _merge_nodes(bk) if re.fullmatch(rf"[A-Z]+{first}:[A-Z]+{first}", m.get("ref") or "")]
    have = {m.get("ref") for m in _merge_nodes(bk)}
    rows = max(need, cap)
    for i in range(rows):
        r, it = first + i, (items[i] if i < len(items) else None)
        if it is not None and i:
            row = bk._row(r)
            for k, v in attrs.items():
                row.attrib.setdefault(k, v)
            for a in style:
                bk.cell(f"{a}{r}").set("s", style[a])
            for ref in merges:
                nr = re.sub(r"\d+", str(r), ref)
                if nr not in have:
                    e = copy.copy(_merge_nodes(bk)[0])
                    e.set("ref", nr)
                    bk.root.find(_N + "mergeCells").append(e)
        for a, k in cols.items():
            v = None if it is None else (i + 1 if k == "no" else it.get(k))
            bk.set(f"{a}{r}", value=v) if v not in (None, "") else bk.clear(f"{a}{r}")
        for a, f in forms.items():
            if it is not None:
                bk.set(f"{a}{r}", formula=_copy_formula(f, i))
            elif i:
                bk.clear(f"{a}{r}")
    m = bk.root.find(_N + "mergeCells")
    if m is not None:
        m.set("count", str(len(m)))
    return bk.full_calc().save()


def standard() -> tuple:
    """ひな形が無い時の形 (Excel, 割り振り)"""
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "一覧"
    line = Side(style="thin", color="B7BEC9")
    wide = {"drawing_no": 24, "part_name": 22, "customer": 20, "size": 18, "remark": 24, "no": 5, "qty": 7}
    cols = {}
    for i, k in enumerate(STD_COLS, 1):
        a = get_column_letter(i)
        cols[a] = k
        h, d = ws.cell(1, i, LABEL[k].replace("番号(1から)", "No.")), ws.cell(2, i)
        h.font, d.font = Font(name="游ゴシック", bold=True, color="FFFFFF"), Font(name="游ゴシック")
        h.fill, h.alignment = PatternFill("solid", fgColor="1F5FBF"), Alignment(horizontal="center", vertical="center")
        h.border = d.border = Border(left=line, right=line, top=line, bottom=line)
        if k.endswith("_yen") or k in ("cost", "unit_price", "amount"):
            d.number_format = "#,##0"
        ws.column_dimensions[a].width = wide.get(k, 11)
    ws.freeze_panes = "A2"
    ws.page_setup.orientation, ws.page_setup.paperSize, ws.page_setup.fitToHeight = "landscape", 9, 0
    ws.sheet_properties.pageSetUpPr = openpyxl.worksheet.properties.PageSetupProperties(fitToPage=True)
    ws.print_title_rows = "1:1"
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue(), {"sheet": "一覧", "first_row": 2, "cols": cols}


def line(r: dict) -> dict:
    """一覧の1行(store.summary)→ Excel に入れる値"""
    m = re.fullmatch(r"φ([\d.]+)×([\d.]+)", str(r.get("size") or ""))
    s = [float(x) for x in str(r.get("size") or "").split("×")] if re.fullmatch(r"[\d.]+×[\d.]+×[\d.]+", str(r.get("size") or "")) else []
    s.sort()
    sp = r.get("sup") or {}
    g = lambda k, f="yen": (sp.get(k) or {}).get(f)   # noqa: E731
    out = {k: r.get(k) for k in LABEL}
    out.update(cost=r.get("decided_cost") if r.get("decided_cost") is not None else r.get("cost"),
               unit_price=r.get("decided_price") if r.get("decided_price") is not None else r.get("unit_price"),
               input_at=str(r.get("input_at") or "")[:16].replace("T", " ").replace("-", "/"),
               t=s[0] if s else None, w=s[1] if s else None, l=s[2] if s else (float(m[2]) if m else None), dia=float(m[1]) if m else None,
               hakudo_yen=g("hakudo"), shinx_yen=g("shinx"), misumi_yen=g("misumi"), hakudo_no=g("hakudo", "web_no"), shinx_no=g("shinx", "web_no"), hakudo_note=g("hakudo", "note"), shinx_note=g("shinx", "note"),
               shinx_delivery=g("shinx", "delivery"), shinx_spec=g("shinx", "spec"))
    try:
        if r.get("decided_price") is not None and r.get("qty"):
            out["amount"] = round(float(r["decided_price"]) * float(r["qty"]))
    except (TypeError, ValueError):
        pass
    return out


# ---------------------------------------------------------------- 登録・一覧
def _dir(fid: str) -> Path:
    d = (FORMS / str(fid)).resolve()
    if FORMS.resolve() not in d.parents:
        raise ValueError("ひな形の場所が正しくありません")
    return d


def _meta(d: Path) -> dict:
    try:
        return yaml.safe_load((d / "meta.yaml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}


def _wmeta(d: Path, m: dict) -> None:
    (d / "meta.yaml").write_text(yaml.safe_dump(m, allow_unicode=True, sort_keys=False), encoding="utf-8")


def forms() -> list:
    out = []
    if FORMS.is_dir():
        for d in sorted(FORMS.iterdir()):
            m = _meta(d) if d.is_dir() else {}
            if m:
                out.append({"id": d.name, "name": m.get("name") or d.name, "default": bool(m.get("default")), "created": m.get("created"), "mapping": m.get("mapping") or {}})
    return out


def register(name: str, filename: str, data: bytes) -> dict:
    if Path(filename).suffix.lower() not in (".xlsx", ".xlsm"):
        raise ValueError("ひな形は Excel(.xlsx / .xlsm)を選んでください")
    try:
        mp = analyze(data)
        render(data, mp, [{k: 1 for k in LABEL}] * 3)          # 書き込めるか、登録の時に試す
    except ValueError:
        raise
    except Exception as ex:  # noqa: BLE001
        raise ValueError(f"このExcelは使えませんでした({type(ex).__name__})。Excelで開いて .xlsx で保存し直してから、もう一度選んでください") from ex
    with _LOCK:
        base = safe_name(name or Path(filename).stem)
        fid, k = base, 2
        while (FORMS / fid).exists():
            fid, k = f"{base}_{k}", k + 1
        first = not forms()
        d = FORMS / fid
        d.mkdir(parents=True)
        (d / "原本.xlsx").write_bytes(data)
        _wmeta(d, {"name": name or Path(filename).stem, "created": datetime.now().isoformat(timespec="seconds"), "source_name": filename, "default": first, "mapping": mp})
    return {"id": fid, "mapping": mp}


def set_col(fid: str, col: str, field: Optional[str]) -> None:
    if field and field not in LABEL or not re.fullmatch(r"[A-Z]{1,3}", col or ""):
        raise ValueError("列か項目が正しくありません")
    with _LOCK:
        d = _dir(fid)
        m = _meta(d)
        cols = m["mapping"].setdefault("cols", {})
        cols[col] = field
        if not field:
            cols.pop(col)
        m["mapping"]["cols"] = dict(sorted(cols.items(), key=lambda x: column_index_from_string(x[0])))
        _wmeta(d, m)


def set_default(fid: str) -> None:
    """既定のひな形。"" = 標準の形"""
    with _LOCK:
        for f in forms():
            d = _dir(f["id"])
            m = _meta(d)
            m["default"] = f["id"] == fid
            _wmeta(d, m)


def delete(fid: str) -> None:
    with _LOCK:
        shutil.rmtree(_dir(fid))


def export(rows: list, fid: Optional[str] = None) -> dict:
    """選んだ図面を1つの Excel に。fid が無ければ既定のひな形、それも無ければ標準"""
    if not rows:
        raise ValueError("図面を選んでください")
    fs = forms()
    f = next((x for x in fs if x["id"] == fid), None) if fid else next((x for x in fs if x["default"]), None)
    if f:
        tpl, mp, nm = (_dir(f["id"]) / "原本.xlsx").read_bytes(), f["mapping"], f["name"]
    else:
        (tpl, mp), nm = standard(), "図面一覧"
    data = render(tpl, mp, [line(r) for r in rows])
    with _LOCK:
        OUT.mkdir(parents=True, exist_ok=True)
        from .server_id import sid
        nm2 = f"{safe_name(nm)}_{sid()}"                        # サーバーの番号(別のサーバーの【4】とまとめても上書きしない)
        base = f"{nm2}_{datetime.now():%y%m%d}"                 # 名前の終わりは日付
        p, k = OUT / f"{base}.xlsx", 2
        while p.exists():
            p = OUT / f"{nm2}_{k}_{datetime.now():%y%m%d}.xlsx"
            k += 1
        p.write_bytes(data)
    return {"name": p.name, "count": len(rows), "form": nm}
