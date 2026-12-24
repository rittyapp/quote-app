"""取引先一覧(マスター)を Excel に出す・Excel から入れる(2026-12-23・12-24 ユーザー指示)。非表示の会社も全部、仕入先No の順に出す

- 出す: 画面の1行 = 1行。「元の会社名」は どの仕入先かの目印なので変えない
- 入れる: 先に変わる所だけを見せ(plan)、押したら保存する(apply)。1回だけ元に戻せる(undo)
- 出した時の値を隠しシートに持たせ、Excel で変えた所だけを入れる。Excel を直している間に ほかの人が画面で変えた所は上書きしない
- Excel から行を消しても、取引先は消さない(一覧から外すのは「非表示」の ○)"""
from __future__ import annotations

import io
import re
import unicodedata
import zipfile
from datetime import datetime

from . import buy_quotes as bq

CODE, KEY, NAME, ALIAS, MAIN, HIDE, COUNT, NOTE = "仕入先No", "元の会社名(変えない)", "正式な会社名", "正規化する言葉", "区分(見るだけ)", "非表示", "見積の行数(見るだけ)", "メモ"
SC = {({**bq.SCOPE_LABEL, **bq.FLAG_LABEL})[k]: k for k in ("customer", "material", "machining", "welding", "heat", "surface", "assembly", "purchase", "electric", "design", "trading")}
MARKS = [*SC, HIDE]
HEAD = [CODE, KEY, NAME, ALIAS, MAIN, *MARKS, COUNT, NOTE]
WIDTH = [14, 30, 32, 44, 26, *[9] * len(SC), 9, 14, 60]
SHEET = "取引先一覧"
BASE = "_元"
OLD_HEAD = {"取引先番号": CODE, "仕入先NO": CODE, "仕入先番号": CODE}      # 前に出した Excel の見出しも読む(2026-12-23 に名前を変えた)
MAX_BYTES = 10 * 1024 * 1024
_ON, _OFF = {"○", "〇", "◯", "●", "O", "1", "レ", "✓", "✔", "☑", "TRUE", "はい", "有", "YES"}, {"", "0", "×", "✕", "X", "-", "ー", "―", "☐", "FALSE", "いいえ", "無", "NO"}
_UNDO: dict = {}


def _t(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return unicodedata.normalize("NFKC", str(v)).strip()


def _split(s) -> list:
    return [x.strip() for x in re.split(r"[、,\n]", _t(s)) if x.strip()]


def _line(s: dict) -> dict:
    sc = {**(s.get("scope") or {}), **(s.get("flags") or {})}
    return {CODE: str(s.get("code") or ""), KEY: str(s["name"]), NAME: _t(s["name"]), ALIAS: "、".join(_t(a) for a in s.get("aliases") or []), MAIN: f"{s.get('main') or ''} {s.get('price_range') or ''}".strip(),
            **{h: "○" if sc.get(k) else "" for h, k in SC.items()}, HIDE: "○" if s.get("hidden") else "", NOTE: str(s.get("note") or "").strip()}


def export() -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation
    cnt: dict = {}
    for q in bq.all_quotes():
        if q.get("origin") != "market" and q.get("supplier"):
            n = _t(q["supplier"])
            cnt[n] = cnt.get(n, 0) + 1
    rows = [{**_line(s), COUNT: cnt.get(_t(s["name"])) or ""} for s in bq.supplier_table(hidden=True)]      # 仕入先No の順
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET
    base = wb.create_sheet(BASE)
    base.sheet_state = "veryHidden"
    fn, gray = "Yu Gothic", PatternFill("solid", fgColor="F2F2F2")
    for sh in (ws, base):
        sh.append(HEAD)
        for i, r in enumerate(rows, 2):
            for c, h in enumerate(HEAD, 1):
                x = sh.cell(i, c)
                x.value = r[h] if r[h] != "" else None
                if isinstance(r[h], str) and r[h]:
                    x.data_type = "s"                       # 「=」で始まる名前を計算式にしない
    look = {KEY, MAIN, COUNT}
    for c, (h, w) in enumerate(zip(HEAD, WIDTH), 1):
        x = ws.cell(1, c)
        ws.column_dimensions[x.column_letter].width = w
        x.font, x.fill = Font(name=fn, bold=True, color="FFFFFF"), PatternFill("solid", fgColor="7F7F7F" if h in look else "1F4E79")
        x.alignment = Alignment(vertical="center", horizontal="center", wrap_text=True)
        for r in range(2, len(rows) + 2):
            y = ws.cell(r, c)
            y.font = Font(name=fn, color="7F7F7F" if h in look else "000000")
            y.alignment = Alignment(vertical="center", horizontal="center" if h in MARKS or h in (COUNT, CODE) else None, wrap_text=h in (ALIAS, NOTE))
            if h in look:
                y.fill = gray
        if h == CODE:                                       # 文字の欄にして、0012 の先頭の 0 が消えないようにする(下に足す行も)
            for r in range(2, len(rows) + 201):
                ws.cell(r, c).number_format = "@"
    ws.row_dimensions[1].height = 32
    a, b = (ws.cell(1, HEAD.index(h) + 1).column_letter for h in (MARKS[0], MARKS[-1]))
    dv = DataValidation(type="list", formula1='"○"', allow_blank=True, showErrorMessage=False)
    ws.add_data_validation(dv)
    dv.add(f"{a}2:{b}{len(rows) + 200}")
    ws.freeze_panes = "D2"
    ws.auto_filter.ref = f"A1:{ws.cell(1, len(HEAD)).column_letter}{max(2, len(rows) + 1)}"
    ws.page_setup.orientation, ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = "landscape", 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_title_rows = "1:1"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _read(data: bytes) -> tuple:
    """(行 [(行番号, {見出し: 値})], 出した時の値 {元の会社名: 行} か None, ある見出し)"""
    from openpyxl import load_workbook
    from openpyxl.utils.exceptions import InvalidFileException
    if len(data) > MAX_BYTES:
        raise ValueError("ファイルが大きすぎます(10MBまで)")
    try:
        wb = load_workbook(io.BytesIO(data), data_only=True)
    except (InvalidFileException, zipfile.BadZipFile, KeyError, OSError, ValueError):
        raise ValueError("Excel(.xlsx)として読めません。「Excel出力」で出したファイルを直して入れてください") from None

    def table(ws):
        it = list(ws.iter_rows(values_only=True))
        for i, r in enumerate(it[:10]):
            hs = [OLD_HEAD.get(_t(x), _t(x)) for x in r]
            if _t(NAME) in hs:
                col = {h: hs.index(_t(h)) for h in HEAD if _t(h) in hs}
                return [(i + 2 + n, {h: r2[c] if c < len(r2) else None for h, c in col.items()}) for n, r2 in enumerate(it[i + 1:])], col
        return None, {}
    base = None
    if BASE in wb.sheetnames:
        b, _ = table(wb[BASE])
        base = {str(r.get(KEY) or ""): r for _, r in b or []}
    for ws in wb.worksheets:
        if ws.title != BASE:
            rows, col = table(ws)
            if rows is not None:
                return rows, base, col
    raise ValueError(f"見出し「{NAME}」が見つかりません。「Excel出力」で出したファイルを直して入れてください")


def _mark(v):
    t = _t(v).upper()
    return True if t in {_t(x).upper() for x in _ON} else False if t in {_t(x).upper() for x in _OFF} else None


def plan(data: bytes) -> dict:
    """入れると変わる所 {changes: [{row, name, add, diff: [文]}], errors: [...], _do: [保存する中身]}"""
    rows, base, col = _read(data)
    table = bq.supplier_table(hidden=True)
    by = {bq.nk(s["name"]): s for s in table}
    out, errs, seen, todo = [], [], {}, []
    names = {k: k for k in by}                                 # 保存した後の名前 → 元(名前のぶつかりを見る)
    for n, r in rows:
        key, name = str(r.get(KEY) or "").strip(), _t(r.get(NAME))
        if not key and not name:
            if any(_t(v) for h, v in r.items() if h != COUNT):
                errs.append(f"{n}行目: 会社名が空です")
            continue
        if not name:
            errs.append(f"{n}行目: 「{_t(key)}」の{NAME}が空です(一覧から外す時は「非表示」を ○ にしてください)")
            continue
        k = bq.nk(key or name)
        cur = by.get(k)
        if k in seen:
            errs.append(f"{n}行目: 「{_t(key or name)}」が {seen[k]}行目と同じです。1行にしてください")
            continue
        seen[k] = n
        bad = [h for h in MARKS if h in col and _mark(r.get(h)) is None]
        if bad:
            errs.append(f"{n}行目: 「{name}」の {'・'.join(bad)} は、○ か空にしてください")
            continue
        now = _line(cur) if cur else {h: "" for h in HEAD}
        old = (base or {}).get(key) or now
        diff, new = [], {"name": cur["name"] if cur else name, "new_name": None, "aliases": None, "scope": None, "note": None, "code": None, "flags": None, "hidden": None, "exact": True}
        if cur and name != _t(old.get(NAME)) and name != now[NAME]:
            t = bq.nk(name)
            if t != k and t in names:
                errs.append(f"{n}行目: 「{name}」という仕入先がもうあります。同じ会社なら、「{name}」の行の{ALIAS}に「{now[NAME]}」を入れてください")
                continue
            names.pop(k, None)
            names[t] = k
            new["new_name"] = name
            diff.append(f"会社名: {now[NAME]} → {name}")
        if not cur and bq.nk(name) in names:
            errs.append(f"{n}行目: 「{name}」という仕入先がもうあります")
            continue
        if ALIAS in col:
            a, o, c = _split(r.get(ALIAS)), _split(old.get(ALIAS)), _split(now[ALIAS])
            if {bq.nk(x) for x in a} != {bq.nk(x) for x in o} and {bq.nk(x) for x in a} != {bq.nk(x) for x in c}:
                new["aliases"] = a
                diff.append(f"{ALIAS}: {'、'.join(c) or 'なし'} → {'、'.join(a) or 'なし'}")
        on = {**((cur or {}).get("scope") or {}), **((cur or {}).get("flags") or {})}
        ch = {h: _mark(r.get(h)) for h, x in SC.items() if h in col and _mark(r.get(h)) != bool(_mark(old.get(h))) and _mark(r.get(h)) != bool(on.get(x))}
        diff += [f"{h}: {'○ にする' if v else '外す'}" for h, v in ch.items()]
        if not cur or any(SC[h] in bq.SCOPE_KEYS for h in ch):
            new["scope"] = {x: bool(on.get(x)) for x in bq.SCOPE_KEYS} | {SC[h]: v for h, v in ch.items() if SC[h] in bq.SCOPE_KEYS}
        fl = {SC[h]: v for h, v in ch.items() if SC[h] in bq.FLAG_LABEL}
        if fl:
            new["flags"] = fl
        if HIDE in col:
            v, was = _mark(r.get(HIDE)), bool((cur or {}).get("hidden"))
            if v != bool(_mark(old.get(HIDE))) and v != was:
                new["hidden"] = v
                diff.append("非表示にする" if v else "表示に戻す")
        if CODE in col:
            v = bq.clean_code(r.get(CODE))
            if v != bq.clean_code(old.get(CODE)) and v != now[CODE]:
                new["code"] = v
                diff.insert(0, f"{CODE}: {now[CODE] or 'なし'} → {v or 'なし'}")
        if NOTE in col:
            m = str(r.get(NOTE) if r.get(NOTE) is not None else "").strip()
            if _t(m) != _t(old.get(NOTE)) and _t(m) != _t(now[NOTE]):
                new["note"] = m
                diff.append(f"メモ: {now[NOTE] or 'なし'} → {m or 'なし'}")
        if diff or not cur:
            if not cur:
                names[bq.nk(name)] = bq.nk(name)
            if new["note"] is None:
                new["note"] = now[NOTE]                        # 元の表の備考を、画面で直した行に移す時に落とさない
            if new["aliases"] is None and cur and (new["new_name"] or new["scope"] is not None):
                new["aliases"] = list(cur.get("aliases") or [])
            out.append({"row": n, "name": name, "add": not cur, "diff": diff})
            todo.append(new)
    return {"changes": out, "errors": errs, "rows": len(seen), "_do": todo}


def apply(data: bytes) -> tuple:
    """変わる所を保存する(読めない行があれば、その行だけ飛ばす)。(結果, 変わった仕入先の名前)"""
    p = plan(data)
    todo = p.pop("_do")
    names = []
    if todo:
        before = bq.SCOPE_EDIT.read_bytes() if bq.SCOPE_EDIT.exists() else None
        names = [r["name"] for r in bq.save_suppliers(todo)]
        _UNDO.update(before=before, after=bq.SCOPE_EDIT.read_bytes(), names=names + [x["name"] for x in todo], at=datetime.now().isoformat(timespec="seconds"))
    return p, names


def undo() -> list:
    """直前の Excel入力を元に戻す。その後に画面で変えていたら戻さない"""
    if not _UNDO:
        raise ValueError("元に戻せる Excel入力がありません")
    with bq._LOCK:
        if not bq.SCOPE_EDIT.exists() or bq.SCOPE_EDIT.read_bytes() != _UNDO["after"]:
            raise ValueError("Excel入力の後に仕入先が変えられているので、まとめては戻せません。画面で直してください")
        if _UNDO["before"] is None:
            bq.SCOPE_EDIT.unlink()                          # 入れる前はマスターのファイルがまだ無かった
        else:
            bq.SCOPE_EDIT.write_bytes(_UNDO["before"])
        bq.fresh.forget(bq.SCOPE_EDIT)
    bq._CACHE["sig"] = None
    names = _UNDO["names"]
    _UNDO.clear()
    return names
