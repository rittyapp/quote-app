"""仕入れ見積もり(仕入先・外注先からの見積)を、図面の原価に使う(2026-12-11 ユーザー指示)。

- 見積の1行 = 図番・仕入先・日付・数量・単価・含む範囲(材料/加工/熱処理/表面処理)・元の資料(ファイルとページ)
  置き場: db/buy_quotes.jsonl(足していくだけ。直しは同じ id の新しい行が有効。消す時は "deleted": true)
  もう読んである【5】の明細(market/records.jsonl の図番がある行)も、同じ形で候補に出す(id = "m:…")
- 含む範囲: 見積の行に書いてあればそれ。無ければ仕入先の表(market/suppliers.csv の 材料込み・加工込み・表面処理込み・熱処理込み・全加工込み)
  仕入先の名前・範囲・No は db/取引先一覧.json(マスター。market/suppliers.csv は最初に1回だけ取り込み、変えない)
- 原価の決め方: 同じ図番の見積のうち、図面の数量に一番近い数量の行を仕入先・資料ごとに1つ選ぶ。
  「仕入れ値 + 見積に含まれない分(アプリの計算)」が一番安い物を自動で選ぶ。人が選んだ物(db/buy_quote_pick.json)があればそれ
- 取り込み: Excel・CSV(列の名前で見分ける) / PDF・FAX の画像(OCR。AIは使わない)。資料は 【5】仕入れ見積もり\\取込\\年月\\ に置く
"""
from __future__ import annotations

import csv
import io
import json
import re
import threading
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import fresh
from .paths import BUY, DB, MARKET
from .pdf_lock import PDF, opened
from .to_pdf import IMAGE_EXT, safe_bytes

STORE = DB / "buy_quotes.jsonl"
PICK = DB / "buy_quote_pick.json"
SCOPE_EDIT = DB / "取引先一覧.json"                 # 取引先のマスター(2026-12-24 ユーザー指示)。無い時は、前の supplier_scope.json と market/suppliers.csv から作る
IMPORT_DIR_NAME = "取込"
SCOPE_KEYS = ("material", "machining", "heat", "surface")
FLAG_LABEL = {"customer": "お客様", "welding": "溶接", "assembly": "組立", "purchase": "購入品", "electric": "電機", "design": "設計", "trading": "商社"}      # 範囲(原価の計算に使う4つ)のほかの印
SCOPE_LABEL = {"material": "材料", "machining": "加工", "heat": "熱処理", "surface": "表面処理"}
_LOCK = threading.Lock()
_CACHE: dict = {"sig": None, "rows": [], "dup": {}}


# ---------------------------------------------------------------- 文字をそろえる
def nk(s) -> str:
    s = unicodedata.normalize("NFKC", str(s or "")).upper()
    s = re.sub(r"[\s　]", "", s)
    return re.sub(r"[‐‑‒–—―−ｰー]", "-", s)


def dno_key(s) -> str:
    """図番の照合キー: 全角半角・空白・ハイフンの種類をそろえ、ハイフンも外す(OCR・手入力の揺れ)"""
    return nk(s).replace("-", "").replace("_", "")


def _num(v) -> Optional[float]:
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = unicodedata.normalize("NFKC", str(v)).replace(",", "").replace("円", "").replace("¥", "").replace("\\", "").strip()
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return float(m.group(0)) if m else None


_DATE_RE = re.compile(r"(20\d{2}|R\d{1,2}|令和\s*\d{1,2})\s*[./年-]\s*(\d{1,2})\s*[./月-]\s*(\d{1,2})")


def _ymd(m) -> Optional[str]:
    y = m.group(1)
    if y.startswith("R") or y.startswith("令和"):
        y = str(2018 + int(re.sub(r"\D", "", y)))
    try:
        return datetime(int(y), int(m.group(2)), int(m.group(3))).strftime("%Y-%m-%d")
    except ValueError:
        return None


def _date(v) -> Optional[str]:
    """日付。書類の文から探す時は、発行日・見積日の近くを優先し、有効期限・納期の日付と未来の日付は使わない(2026-12-11)"""
    if v in (None, ""):
        return None
    if hasattr(v, "strftime"):
        return v.strftime("%Y-%m-%d")
    s = unicodedata.normalize("NFKC", str(v))
    found = []
    for m in _DATE_RE.finditer(s):
        d = _ymd(m)
        if not d:
            continue
        before = s[max(0, m.start() - 12):m.start()]
        found.append((d, before))
    if not found:
        return None
    today = datetime.now().strftime("%Y-%m-%d")
    for d, b in found:
        if re.search(r"発行|見積日|作成日|日付", b) and d <= today:
            return d
    ok = [d for d, b in found if d <= today and not re.search(r"有効|期限|納期|納入", b)]
    return ok[0] if ok else None


# ---------------------------------------------------------------- 保存
def _load_store() -> list[dict]:
    rows = {}
    try:
        for ln in STORE.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            rows[r["id"]] = {**rows.get(r["id"], {}), **r}
    except OSError:
        pass
    return [r for r in rows.values() if not r.get("deleted")]


def _market_rows() -> list[dict]:
    out = []
    p = MARKET / "records.jsonl"
    try:
        lines = p.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return out
    for i, ln in enumerate(lines):
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if not r.get("drawing_no") or not r.get("unit_price"):
            continue
        scope = None
        if any(k in r for k in ("material_included", "machining_included")):
            scope = {"material": bool(r.get("material_included")), "machining": bool(r.get("machining_included")),
                     "heat": bool(r.get("heat_included")), "surface": bool(r.get("surface_included"))}
        out.append({"id": f"m:{i}", "origin": "market", "drawing_no": r.get("drawing_no"), "name": r.get("name"),
                    "supplier": r.get("supplier_name"), "date": r.get("doc_date"), "qty": r.get("qty"),
                    "unit_price": r.get("unit_price"), "scope": scope, "scope_word": r.get("scope_word"),
                    "file": r.get("source_file"), "page": r.get("page") or 1})
    return out


def _fix_ocr(r: dict) -> None:
    """シンクスの資料は、材質の数字に英字の O が混ざらない(2026-12-23 ユーザー指示)。OCR が読んだ品名・材質・サイズだけ直す。人が入れた欄は変えない。
    読むたびに直すので、前に取り込んだ行にも効く(保存してある読み取りはそのまま)"""
    if not r.get("ocr") or "シンクス" not in unicodedata.normalize("NFKC", str(r.get("supplier") or "")):
        return
    from .read_profiles import fix_grade, fix_size
    hf = r.get("human_fields") or []
    for k in ("name", "grade", "size"):
        if r.get(k) and k not in hf:
            r[k] = fix_size(fix_grade(r[k])) if k == "size" else fix_grade(r[k])


def all_quotes() -> list[dict]:
    """取り込んだ見積 + 【5】の読み取り済み明細(変わった時だけ読み直す)"""
    from . import buy5_batch, buy_draw
    sig = (buy5_batch.files_ver(), *(fresh.mtime_ns(p) for p in (STORE, MARKET / "records.jsonl", SCOPE_EDIT, buy_draw.PAGES)))
    if _CACHE["sig"] != sig:
        mine = _load_store()
        dup = buy_draw.dup_files({r.get("file") for r in mine if r.get("human_fields")}, buy5_batch.files_now())
        _CACHE["dup"] = dup
        if dup:                                                             # 中身が同じ資料の行は、片方だけ使う
            mine = [r for r in mine if r.get("file") not in dup]
        moved = {r.get("src_name") for r in mine if r.get("src_name")}      # 【5】から取り込んだ資料は、前の読み取り(market)を出さない(2重)
        rows = mine + [r for r in _market_rows() if Path(str(r.get("file") or "")).name not in moved]
        ed, names = _scope_edits(), {}
        for r in rows:
            r["_key"] = dno_key(r.get("drawing_no"))
            raw = r.get("supplier") if "supplier" in (r.get("human_fields") or []) else r.get("supplier_raw") or r.get("supplier")      # 人が割り当てた会社が最優先(2026-12-24)
            raw = raw or sender(r.get("file"))
            if raw not in names:                       # 会社名ごとに1回だけ調べる(何千行あっても会社は数十。2026-12-24)
                names[raw] = _entry_for(raw, ed)
            e = names[raw]
            if not e or _TEMP_NAME.match(str(e.get("name") or "")):              # 中の社名が一覧に無い: 送り元(ファイル名の頭)を覚えていれば、その会社
                s = sender(r.get("file"))
                if s and "supplier" not in (r.get("human_fields") or []):
                    if ("", s) not in names:
                        names["", s] = registered(s, ed)
                    e = names["", s] or e
            r["supplier_raw"] = raw
            r["supplier"] = e["name"] if e else raw
            _fix_ocr(r)
        _CACHE.update(sig=sig, rows=rows)
    return _CACHE["rows"]


def sender(file) -> Optional[str]:
    """ファイル名の頭(送り元の電話番号か会社名)。日時だけの名前なら None"""
    fn = from_filename(Path(str(file or "")).name)
    return f"電話 {fn['phone']}" if fn.get("phone") else fn.get("name_hint")


_TEMP_NAME = re.compile(r"^\W*(履歴あり|電話)\W*\d[\d\- ]{7,}")


def registered(name, ed: Optional[dict] = None) -> Optional[dict]:
    """取引先一覧(マスター)にある会社か。番号だけの仮の名前(「電話 0900…」「履歴あり0900…」)は登録なしとみなす"""
    e = _entry_for(name, ed) if name else None
    return e if e and not _TEMP_NAME.match(unicodedata.normalize("NFKC", str(e.get("name") or ""))) else None


def save_edits(items: list) -> tuple:
    """画面からの保存 [(qid, fields)]。仕入先を割り当てた時は、ファイル名の頭(送り元)も その会社の「正規化する言葉」に覚え、同じ送り元の資料が これまでの分も これからの分も その会社になる(2026-12-24 ユーザー指示)。
    送り元がもう別の会社に登録されている時は覚えない(その資料だけ変える)。(直した行, 覚えた物 [{"sender", "supplier", "n"}])"""
    by, ed, learn = {r["id"]: r for r in all_quotes()}, _scope_edits(), {}
    for q, f in items:
        e = registered(f.get("supplier"), ed)
        if not e:
            continue
        s = sender(q.split(":", 2)[2] if q.startswith("d:") else (by.get(q) or {}).get("file"))
        if s and len(nk(s)) >= 3 and not registered(s, ed):
            learn.setdefault(s, e)
    if learn:
        add: dict = {}
        for s, e in learn.items():
            add.setdefault(e["name"], []).append(re.sub(r"^電話 ", "", s))
        save_suppliers([{"name": n, "aliases": list(next(v for v in ed.values() if v["name"] == n).get("aliases") or []) + a, "hidden": False, "exact": True} for n, a in add.items()])
        ed = _scope_edits()
    left = []
    for q, f in items:                               # 覚えた事で その会社になった図面だけのページは、行を作らない
        if q.startswith("d:") and set(f) == {"supplier"}:
            e, t = registered(sender(q.split(":", 2)[2]), ed), registered(f["supplier"], ed)
            if e and t and e["name"] == t["name"]:
                continue
        left.append((q, f))
    rows = edit_rows(left) if left else []
    return rows, [{"sender": s, "supplier": e["name"]} for s, e in learn.items()]


def add_rows(rows: list[dict], by: str = "取込") -> list[dict]:
    now = datetime.now().isoformat(timespec="seconds")
    out = []
    with _LOCK:
        STORE.parent.mkdir(parents=True, exist_ok=True)
        with STORE.open("a", encoding="utf-8") as f:
            for i, r in enumerate(rows):
                r = {**r, "id": r.get("id") or f"q{datetime.now():%y%m%d%H%M%S}{i:03d}", "at": now, "by": by}
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
                out.append(r)
        fresh.forget(STORE)
    _CACHE["sig"] = None
    return out


def edit_row(qid: str, fields: dict) -> dict:
    return edit_rows([(qid, fields)])[0]


def edit_rows(items: list) -> list[dict]:
    """[(qid, fields)] をまとめて直す。読むのも書くのも1回(2026-12-22。前は1行ごとに全部を読み直していた)"""
    by = {r["id"]: r for r in all_quotes()}
    return add_rows([_edited(by.get(q), q, f) for q, f in items], "人")


def _edited(base: Optional[dict], qid: str, fields: dict) -> dict:
    """取り込んだ見積の1行を直した行(図番の付け直し・範囲・消す)。【5】の読み取り(m:…)は直さず、直した行を新しく足す"""
    if not base and qid.startswith("d:"):          # 単価の行が無い図面のページに、人が値を入れた → 新しい行にする(2026-12-24)
        _, page, rel = qid.split(":", 2)
        d = next((x for x in _drawing_rows(set()) if x["id"] == qid), None)
        if not d:
            raise ValueError("この図面のページが見つかりません")
        return {"id": f"dq:{page}:{rel}", "origin": "buy5", "drawing_no": "", "qty": 1, "supplier": d["supplier"], "date": d["date"], "file": rel, "page": int(page), **fields,
                "human_fields": sorted(k for k in fields if k != "ignored")}
    if not base:
        raise ValueError("見積が見つかりません")
    typed = [k for k, v in fields.items() if k not in ("ignored",) and str(v if v is not None else "") != str(base.get(k) if base.get(k) is not None else "")]
    hf = sorted(set(base.get("human_fields") or []) | set(typed))   # 人が入れた欄(画面で色を変える。2026-12-11)
    if base.get("origin") == "market":
        new = {k: v for k, v in base.items() if not k.startswith("_")}
        new.update(fields, id=None, origin="market_edit", replaces=qid, human_fields=hf)
        return new
    return {"id": qid, **fields, "human_fields": hf}


# ---------------------------------------------------------------- 仕入先ごとの含む範囲
_FC: dict = {}


def _cached(path: Path, reader):
    """ファイルが変わった時だけ読み直す(何千行の一覧を出す時に、毎回 CSV・JSON を読まない。2026-12-11)"""
    mt = fresh.mtime_ns(path)
    if mt is None:
        return None
    c = _FC.get(str(path))
    if c and c[0] == mt:
        return c[1]
    v = reader(path)
    _FC[str(path)] = (mt, v)
    return v


def _supplier_csv() -> list[dict]:
    def rd(p):
        with p.open(encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))
    try:
        return _cached(MARKET / "suppliers.csv", rd) or []
    except OSError:
        return []


def _scope_edits() -> dict:
    """取引先のマスター {会社名のキー: 行}。書き換えてよい写しを返す"""
    import copy
    try:
        v = _cached(SCOPE_EDIT, lambda p: json.loads(p.read_text(encoding="utf-8")))
        return copy.deepcopy(v if v is not None else _master_build())
    except (OSError, ValueError):
        return {}


def master_key(v: dict) -> tuple:
    """並び順: 仕入先No の順(数字は数として)。No が無い物は後ろに会社名の順"""
    c = str(v.get("code") or "")
    m = re.match(r"\d+", c)
    return (0, int(m.group(0)) if m else 10 ** 30, c, "") if c else (1, 0, "", nk(v.get("name")))


def _master_write(ed: dict) -> None:
    """呼ぶ側で _LOCK を取る。いつも仕入先No の順で書く"""
    import os
    SCOPE_EDIT.parent.mkdir(parents=True, exist_ok=True)
    tmp = SCOPE_EDIT.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(sorted(ed.items(), key=lambda kv: master_key(kv[1]))), ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, SCOPE_EDIT)
    fresh.forget(SCOPE_EDIT)
    _CACHE["sig"] = None


def master_init() -> None:
    """起動時に1回: マスターがまだ無ければ作る"""
    with _LOCK:
        if not SCOPE_EDIT.exists():
            ed = _scope_edits()
            if ed:
                _master_write(ed)
                print(f"取引先一覧(マスター)を作りました: {len(ed)} 社")


_MB: dict = {"sig": None, "v": {}}


def _master_build() -> dict:
    """マスターが無い時: 前の版で画面から直した分 + 元の CSV。CSV だけの行は src=csv(名前がちょうど同じ時だけ、その会社とみなす)"""
    old, src = SCOPE_EDIT.with_name("supplier_scope.json"), MARKET / "suppliers.csv"
    sig = (str(old), fresh.mtime_ns(old), str(src), fresh.mtime_ns(src))
    if _MB["sig"] == sig:
        return _MB["v"]
    try:
        ed = json.loads(old.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        ed = {}
    edited = dict(ed)
    for r in _supplier_csv():
        raw = (r.get("仕入先名") or "").strip()
        if not raw:
            continue
        on = lambda k: str(r.get(k) or "0").strip() in ("1", "○", "〇", "true", "True")   # noqa: E731,B023
        fl = {k for k, v in {"welding": on("溶接"), "assembly": on("組立"), "trading": "商社" in str(r.get("主区分") or "")}.items() if v}
        main = r.get("主区分") or ""
        e = _entry_for(raw, edited)
        if e:                                         # 画面で直した会社: 区分と印だけ足す
            if not e.get("main") and (main != "不明" or not scope_kind(e.get("scope"))):
                e["main"] = main
            if e.get("scope") is None and r.get("価格範囲"):
                e["price_range"] = e.get("price_range") or r["価格範囲"]
        elif nk(raw) not in ed:
            e = ed[nk(raw)] = {"code": "", "name": raw, "aliases": [a.strip() for a in (r.get("別名") or "").split("/") if a.strip()], "scope": _csv_scope(r), "note": r.get("備考") or "",
                               "main": main, "price_range": r.get("価格範囲") or "", "src": "csv"}
        else:
            continue
        if fl:
            e["flags"] = {**{k: True for k in fl}, **(e.get("flags") or {})}
    _MB.update(sig=sig, v=ed)
    return ed


def _csv_scope(row: dict) -> dict:
    def b(k):
        return str(row.get(k) or "0").strip() in ("1", "○", "〇", "true", "True")
    if b("全加工込み"):
        return {k: True for k in SCOPE_KEYS}
    return {"material": b("材料込み"), "machining": b("加工込み"), "heat": b("熱処理込み"), "surface": b("表面処理込み")}


def _entry_for(raw: str, ed: Optional[dict] = None) -> Optional[dict]:
    """正規化の表(マスターの 正式な会社名・正規化する言葉)で、読み取った会社名に合う物。非表示の会社は、表示している会社に合う物が無い時だけ"""
    ed = _scope_edits() if ed is None else ed
    vs = list(ed.values())
    return _entry_in(raw, [v for v in vs if not v.get("deleted")]) or _entry_in(raw, [v for v in vs if v.get("deleted")])


def _entry_in(raw: str, vs: list) -> Optional[dict]:
    n = nk(raw)
    if not n or not vs:
        return None
    dg = re.sub(r"\D", "", n)
    if len(dg) >= 9:                                  # 電話番号で合わせる(正規化する言葉に電話番号を入れておけば、FAX のファイル名から会社名になる)。「履歴あり0900…」のような仮の名前より先
        for v in vs:
            for a in list(v.get("aliases") or []):
                ad = re.sub(r"\D", "", nk(a))
                if len(ad) >= 9 and ad == dg:
                    return v
    for v in vs:
        if nk(v.get("name")) == n:
            return v
    for v in vs:                                      # 正規化する言葉とちょうど同じ(元の CSV のままの会社も。2026-12-24: 前は CSV の会社の別名を見ていなかった)
        if n in [nk(a) for a in v.get("aliases") or []]:
            return v
    best = None
    for v in vs:
        if v.get("src") == "csv":                     # 元の CSV のままの会社は、名前の一部だけでは合わせない
            continue
        for a in [v.get("name")] + list(v.get("aliases") or []):
            a = nk(a)
            if a and len(a) >= 2 and a in n and (best is None or len(a) > best[0]):
                best = (len(a), v)
    return best[1] if best else None


def canon(raw) -> str:
    """仕入先の名前をそろえる(例 ミクロエース見積専用 → ミクロエース。2026-12-11 ユーザー指示)。表に無ければそのまま"""
    raw = str(raw or "").strip()
    e = _entry_for(raw)
    return e["name"] if e else raw


def save_supplier(name: str, new_name: Optional[str] = None, aliases: Optional[list] = None, scope: Optional[dict] = None, note: Optional[str] = None, code: Optional[str] = None,
                  flags: Optional[dict] = None, hidden: Optional[bool] = None, exact: bool = False) -> dict:
    """取引先の 正式な名前・正規化する言葉・含む範囲・印・メモ・No を マスターに保存。名前を変えた時は元の名前も正規化する言葉に入れる"""
    return save_suppliers([{"name": name, "new_name": new_name, "aliases": aliases, "scope": scope, "note": note, "code": code, "flags": flags, "hidden": hidden, "exact": exact}])[0]


def save_suppliers(items: list) -> list[dict]:
    """何件でも、読むのも書くのも1回(Excel入力。2026-12-23)"""
    with _LOCK:
        ed = _scope_edits()
        out = [_put_supplier(ed, **x) for x in items]
        _master_write(ed)
    return out


def clean_code(v) -> str:
    """仕入先No。文字として扱う(先頭の 0 を消さない)"""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return re.sub(r"\s", "", unicodedata.normalize("NFKC", str(v if v is not None else "")))[:30]


def _put_supplier(ed: dict, name: str, new_name=None, aliases=None, scope=None, note=None, exact=False, code=None, flags=None, hidden=None) -> dict:
    """exact: 名前がちょうど同じ行だけを直す(名前の一部が同じ別の会社と混ぜない)"""
    old = (next((v for v in ed.values() if nk(v.get("name")) == nk(name)), None) if exact else _entry_for(name, ed)) or {}
    okey = next((k for k, v in ed.items() if v is old), None)
    new_name = (new_name or old.get("name") or name).strip()
    al = list(old.get("aliases") or [])
    for a in [name] + list(aliases or []):
        a = str(a or "").strip()
        if a and nk(a) != nk(new_name) and nk(a) not in [nk(x) for x in al]:
            al.append(a)
    if aliases is not None:                      # 画面で消した言葉は消す(元の名前は残す)
        keep = {nk(a) for a in aliases} | {nk(name)}
        al = [a for a in al if nk(a) in keep]
    row = {"code": clean_code(code) if code is not None else old.get("code") or "",       # 仕入先No(自社の番号。2026-12-23 ユーザー指示。前の名前: 取引先番号)
           "name": new_name, "aliases": al,
           "scope": {k: bool(scope.get(k)) for k in SCOPE_KEYS} if scope is not None else old.get("scope"),
           "note": note if note is not None else old.get("note", ""), "at": datetime.now().isoformat(timespec="seconds")}
    fl = {k: True for k in FLAG_LABEL if ((flags or {}).get(k) if k in (flags or {}) else (old.get("flags") or {}).get(k))}
    row.update({k: v for k, v in {"flags": fl, "main": old.get("main"), "price_range": old.get("price_range")}.items() if v})
    if hidden if hidden is not None else old.get("deleted"):
        row["deleted"] = True
    if scope is None and old.get("src") == "csv" and new_name == old.get("name") and aliases is None:
        row["src"] = "csv"                       # No・メモ・印だけ変えた時は、名前の合わせ方を変えない
    if row["scope"] is None:
        csc, _src = _csv_scope_for(name)
        row["scope"] = csc
    if okey and okey != nk(new_name):
        ed.pop(okey, None)
    ed[nk(new_name)] = row
    return row


def delete_supplier(name: str, undo: bool = False) -> dict:
    """一覧で非表示にする(マスターには残る。2026-12-24 ユーザー指示)。undo=True で表示に戻す"""
    save_supplier(name, hidden=not undo, exact=True)
    return {"ok": True}


def _csv_scope_for(name: str) -> tuple[Optional[dict], str]:
    n = nk(name)
    for r in _supplier_csv():
        names = [r.get("仕入先名") or ""] + [a for a in (r.get("別名") or "").split("/") if a.strip()]
        if any(nk(x) and (nk(x) == n or nk(x) in n or n in nk(x)) for x in names):
            return _csv_scope(r), "仕入先の表"
    return None, ""


def supplier_table(hidden: bool = False) -> list[dict]:
    """マスターの一覧(仕入先No の順)。hidden=True は非表示の会社も。見積にだけ出てくる会社は、後ろに「マスターに無い」(new)で足す"""
    ed = _scope_edits()
    seen = {nk(v.get("name")) for v in ed.values()}
    out = []
    for v in sorted(ed.values(), key=master_key):
        if v.get("deleted") and not hidden:
            continue
        csv_ = v.get("src") == "csv"
        out.append({"code": v.get("code") or "", "name": v.get("name"), "aliases": list(v.get("aliases") or []), "main": v.get("main") or "",
                    "price_range": (v.get("price_range") if csv_ else scope_kind(v.get("scope")) or (v.get("price_range") if v.get("scope") is None else "")) or "",      # 画面で決めた範囲があれば、CSV の古い区分を出さない(2026-12-23)
                    "scope": v.get("scope"), "flags": v.get("flags") or {}, "edited": not csv_, "note": v.get("note") or "", **({"hidden": True} if v.get("deleted") else {})})
    for q in all_quotes():                        # 見積にだけ出てくる仕入先も一覧に出す(範囲は未設定)
        n = (q.get("supplier") or "").strip()
        if n and nk(n) not in seen:
            seen.add(nk(n))
            out.append({"name": n, "aliases": [], "main": "", "price_range": "", "scope": None, "flags": {}, "edited": False, "note": "", "new": True})
    return out


def set_supplier_scope(name: str, scope: dict, note: str = "") -> dict:
    return save_supplier(name, scope=scope, note=note)


_SC: dict = {"sig": None, "map": {}}


def supplier_scope(name: str) -> tuple[Optional[dict], str]:
    """仕入先の含む範囲と、どこから決めたか。見つからなければ (None, "")。
    見積の行ごとに呼ぶので、仕入先ごとに1回だけ調べて覚える(2026-12-22: 687行で NAS に何千回も聞いて10秒かかっていた)"""
    sig = (fresh.mtime_ns(SCOPE_EDIT), fresh.mtime_ns(MARKET / "suppliers.csv"))
    c = _SC
    if c["sig"] != sig:
        c.update(sig=sig, map={})
    m = c["map"]
    if name not in m:
        m[name] = _supplier_scope(name)
    return m[name]


def _supplier_scope(name: str) -> tuple[Optional[dict], str]:
    if not name:
        return None, ""
    e = _entry_for(name)
    if e and e.get("scope") and e.get("src") != "csv":
        return e["scope"], "仕入先の表(画面で設定)"
    for x in ([name] + ([e["name"]] + list(e.get("aliases") or []) if e else [])):
        sc, src = _csv_scope_for(x)
        if sc:
            return sc, src
    return None, ""


def scope_of(q: dict) -> tuple[dict, str, bool]:
    """見積の行の含む範囲。(範囲, 出どころ, 確かか)。分からない時は「加工だけ」とみなして要確認"""
    own = {k: bool(v) for k, v in (q.get("scope") or {}).items() if k in SCOPE_KEYS}
    if len(own) == len(SCOPE_KEYS):
        return own, "見積の資料", True
    sc, src = supplier_scope(q.get("supplier") or "")
    if sc:
        base, sure = {k: bool(sc.get(k)) for k in SCOPE_KEYS}, True
    else:
        base, src, sure = {"material": False, "machining": True, "heat": False, "surface": False}, "不明(加工だけとみなす)", False
    if own:
        return {**base, **own}, "見積の資料+" + src, sure
    return base, src, sure


def scope_kind(sc: Optional[dict]) -> str:
    """含む範囲を短い言葉で(2026-12-23 ユーザー指示: 加工のみ / 加工+メッキ含む / 全加工 = 加工+メッキ+熱処理)。材料も込みなら「材料+…」"""
    sc = sc or {}
    m, w, h, f = (bool(sc.get(k)) for k in SCOPE_KEYS)
    if not w:
        inc = [SCOPE_LABEL[k] for k in SCOPE_KEYS if sc.get(k)]
        return "・".join(inc) + "のみ" if inc else ""
    if m and not h and not f:
        return "材料+加工"
    return ("材料+" if m else "") + ("全加工" if h and f else "加工+メッキ含む" if f else "加工+熱処理" if h else "加工のみ")


def scope_label(sc: dict) -> str:
    k = scope_kind(sc)
    return (k if sc.get("material") or not sc.get("machining") else f"{k}(材料は別)") if k else "範囲なし"


# ---------------------------------------------------------------- 図面ごとの候補
def _picks() -> dict:
    try:
        return dict(_cached(PICK, lambda p: json.loads(p.read_text(encoding="utf-8"))) or {})
    except (OSError, ValueError):
        return {}


def set_pick(page_id: str, qid: Optional[str]) -> None:
    """人が選んだ見積(qid)。"off" = 仕入れ見積を使わない / None = 自動(一番安い物)に戻す"""
    with _LOCK:
        p = _picks()
        if qid:
            p[page_id] = {"qid": qid, "at": datetime.now().isoformat(timespec="seconds")}
        else:
            p.pop(page_id, None)
        PICK.parent.mkdir(parents=True, exist_ok=True)
        PICK.write_text(json.dumps(p, ensure_ascii=False, indent=1), encoding="utf-8")
        fresh.forget(PICK)


def pick_of(page_id: str) -> Optional[str]:
    return (_picks().get(page_id) or {}).get("qid")


def doc_url(q: dict) -> Optional[str]:
    if not q.get("file"):
        return None
    from urllib.parse import quote
    return f"/api/buyq/doc?f={quote(str(q['file']))}" + (f"#page={int(q.get('page') or 1)}" if str(q["file"]).lower().endswith(".pdf") else "")


def unsure(q: dict) -> bool:
    """【5】をまとめて読んだ行で、まだ人が確かめていない物(行を直した・「使う」を押した → 確かめた)。原価は一番安い見積を自動で使うので、読み違いの安い値が黙って入らないようにする(2026-12-23)"""
    return bool(q.get("bulk")) and not q.get("human_fields") and q.get("ignored") is not False


def candidates(drawing_no, qty: int) -> list[dict]:
    """同じ図番の見積を、仕入先・資料ごとに、数量が一番近い行1つにまとめる"""
    key = dno_key(drawing_no)
    if not key or len(key) < 3:
        return []
    rows = [q for q in all_quotes() if q.get("_key") == key and _num(q.get("unit_price")) and not q.get("ignored")]
    replaced = {q.get("replaces") for q in rows if q.get("replaces")}
    rows = [q for q in rows if q["id"] not in replaced]
    groups: dict = {}
    for q in rows:
        g = (nk(q.get("supplier")), q.get("date"), q.get("file"), q.get("page"))
        groups.setdefault(g, []).append(q)
    out = []
    for g in groups.values():
        best = min(g, key=lambda q: (abs((_num(q.get("qty")) or 1) - qty), -(_num(q.get("qty")) or 1)))
        sc, src, sure = scope_of(best)
        out.append({"id": best["id"], "supplier": best.get("supplier") or "(仕入先不明)", "date": best.get("date"),
                    "qty": _num(best.get("qty")), "unit_price": round(_num(best.get("unit_price"))), "scope": sc,
                    "scope_label": scope_label(sc), "scope_from": src, "scope_sure": sure, "origin": best.get("origin") or "取込", "unsure": unsure(best),
                    "name": best.get("name"), "doc_url": doc_url(best), "file": best.get("file"), "page": best.get("page")})
    return out


# ---------------------------------------------------------------- 取り込み(Excel・CSV)
HEAD = {"drawing_no": ("図番", "図面番号", "品番", "部品番号", "DWG", "図面No", "図面NO"),
        "name": ("品名", "名称", "部品名"), "size": ("サイズ", "寸法", "外形", "規格寸法"), "qty": ("数量", "個数", "員数", "数"),
        "unit_price": ("単価", "見積単価", "仕入単価", "回答単価", "金額(単価)"), "amount": ("金額", "合計", "見積金額"),
        "supplier": ("仕入先", "会社名", "業者", "外注先", "取引先", "メーカー", "見積先"),
        "date": ("日付", "見積日", "回答日", "発行日"), "range": ("範囲", "加工範囲", "全加工", "一部"),
        "material": ("材料",), "machining": ("加工",), "heat": ("熱処理",), "surface": ("表面処理", "メッキ"),
        "note": ("備考", "メモ")}


def _col_map(header: list) -> dict:
    m = {}
    hs = [nk(h) for h in header]
    for key, words in HEAD.items():
        for i, h in enumerate(hs):
            if i in m.values() or not h:
                continue
            if any(h == nk(w) for w in words) or (key in ("drawing_no", "unit_price", "supplier", "qty", "date", "name", "size")
                                                  and any(nk(w) in h for w in words)):
                m[key] = i
                break
    return m


def _flag(v) -> Optional[bool]:
    if v in (None, ""):
        return None
    s = nk(v)
    if s in ("○", "〇", "◯", "1", "TRUE", "含む", "込", "込み", "有", "あり", "Y", "YES"):
        return True
    if s in ("×", "✕", "0", "FALSE", "含まない", "別", "無", "なし", "N", "NO", "-"):
        return False
    return None


def parse_table(name: str, data: bytes, supplier: str = "", date: str = "") -> list[dict]:
    """Excel・CSV の表を見積の行にする。1行目〜10行目のどこかにある見出し(図番・単価 など)で列を見分ける"""
    ext = Path(name).suffix.lower()
    if ext in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        tables = [[list(r) for r in ws.iter_rows(values_only=True)] for ws in wb.worksheets]
    elif ext == ".csv":
        for enc in ("utf-8-sig", "cp932"):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ValueError("CSV の文字コードが読めません(UTF-8 か Shift-JIS で保存してください)")
        tables = [list(csv.reader(io.StringIO(text)))]
    else:
        raise ValueError("Excel(.xlsx)か CSV を選んでください(.xls は Excel で .xlsx に保存し直してください)")
    out = []
    for rows in tables:
        hi, cm = None, {}
        for i, r in enumerate(rows[:10]):
            m = _col_map([("" if c is None else str(c)) for c in r])
            if "drawing_no" in m and ("unit_price" in m or "amount" in m):
                hi, cm = i, m
                break
        if hi is None:
            continue
        for r in rows[hi + 1:]:
            def g(k):
                i = cm.get(k)
                return r[i] if i is not None and i < len(r) else None
            dno = g("drawing_no")
            if dno in (None, "") or not str(dno).strip():
                continue
            qty = _num(g("qty"))
            up = _num(g("unit_price"))
            if up is None and _num(g("amount")) and qty:
                up = _num(g("amount")) / qty
            if not up:
                continue
            sc = None
            flags = {k: _flag(g(k)) for k in SCOPE_KEYS}
            rng = nk(g("range"))
            if "全" in rng:
                sc = {k: True for k in SCOPE_KEYS}
            elif any(v is not None for v in flags.values()):
                sc = {k: bool(v) for k, v in flags.items() if v is not None}   # 書いてある列だけ(無い列は仕入先の表で決める)
            out.append({"drawing_no": str(dno).strip(), "name": (str(g("name")).strip() if g("name") else None),
                        "size": (str(g("size")).strip() if g("size") else None),
                        "qty": qty or 1, "unit_price": round(up, 2), "supplier": canon((str(g("supplier")).strip() if g("supplier") else supplier)) or None,
                        "date": _date(g("date")) or date or None, "scope": sc, "note": (str(g("note")) if g("note") else None)})
    return out


# ---------------------------------------------------------------- ファイル名からの推定(2026-12-11 ユーザー指示)
def from_filename(name: str) -> dict:
    """FAX のファイル名「0978-25-6817-20261211084459062.pdf」= 送り元の電話番号 + 受け取った日時(17桁)。推定値として使う"""
    stem = unicodedata.normalize("NFKC", Path(str(name or "")).stem)
    stem = re.sub(r"_\d+$", "", stem)                     # 同じ名前の時に付けた _2 などは外す
    out = {}
    m = re.search(r"(20\d{2})(\d{2})(\d{2})\d{9}$", stem)
    if m:
        try:
            out["date"] = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).strftime("%Y-%m-%d")
        except ValueError:
            pass
    head = stem[:m.start()].rstrip("-_ ") if m else stem
    digits = re.sub(r"\D", "", head)
    if 9 <= len(digits) <= 11 and digits.startswith("0") and not re.search(r"[^\d\-\s()]", head):
        out["phone"] = head if "-" in head else digits
        out["phone_digits"] = digits
    elif head and not re.fullmatch(r"[\d\-_ ]*", head):
        out["name_hint"] = head                         # 「CSID」「ｼﾝｸｽｺ-ﾎﾟﾚ-ｼｮﾝ」など、ファイル名の頭が会社名の時
    return out


def file_sha(data: bytes) -> str:
    import hashlib
    return hashlib.sha256(data).hexdigest()


def imported_sha() -> dict:
    """もう取り込んだ資料のハッシュ → 資料の場所(同じ資料を2回読まない)"""
    out = {}
    for q in _load_store():
        if q.get("sha") and q.get("file"):
            out.setdefault(q["sha"], q["file"])
    return out


# ---------------------------------------------------------------- 取り込み(PDF・FAX の画像 → OCR)
def save_doc(name: str, data: bytes) -> str:
    """資料を 【5】仕入れ見積もり\\取込\\年月\\ に置く(同じ名前があれば _2…)。画像は PDF にしてから置く。BUY からの相対パスを返す"""
    name = Path(name.replace("\\", "/")).name.strip() or "仕入れ見積.pdf"
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name)
    folder = BUY / IMPORT_DIR_NAME / datetime.now().strftime("%Y%m")
    folder.mkdir(parents=True, exist_ok=True)
    ext = Path(name).suffix.lower()
    if ext in IMAGE_EXT:
        data = safe_bytes(data, ext)
        name = Path(name).stem + ".pdf"
    dest, i = folder / name, 2
    while dest.exists():
        dest = folder / f"{Path(name).stem}_{i}{Path(name).suffix}"
        i += 1
    dest.write_bytes(data)
    return dest.relative_to(BUY).as_posix()


_ENG: dict = {}


def ocr_params() -> dict:
    """OCR に使う CPU の数(AQ_OCR_THREADS。【5】をまとめて読む時は半分にする)"""
    import os
    n = os.environ.get("AQ_OCR_THREADS")
    return {"EngineConfig.onnxruntime.intra_op_num_threads": int(n)} if n and n.isdigit() else {}


def _engine():
    if "e" not in _ENG:
        from rapidocr import RapidOCR
        try:
            from rapidocr import LangRec
            _ENG["e"] = RapidOCR(params={"Global.log_level": "error", "Rec.lang_type": LangRec.JAPAN, **ocr_params()})
        except Exception:  # noqa: BLE001
            _ENG["e"] = RapidOCR(params={"Global.log_level": "error", "Rec.lang_type": "japan"})
    return _ENG["e"]


RV = 2                              # 読み方の版。これより前に読んだ行は、buy5_batch.redo() が1回だけ読み直す


def _profile_rows(items: list, hd: dict, pr: dict, page: int) -> list[dict]:
    """仕入先ごとの読み方で読んだ明細 → 見積の行"""
    return [{"page": page, **{x: it.get(x) for x in ("drawing_no", "name", "size", "dims", "qty", "unit_price", "amount", "material", "grade", "process", "note", "order_no", "due", "tolerance", "item_no", "ask", "shape")},
             "check": {"ok": it["ok"], "why": it.get("check_why") or []}, "supplier": canon(pr["name"]) or pr["name"], "supplier_raw": pr["name"], "scope": {k: bool(pr.get("scope", {}).get(k)) for k in SCOPE_KEYS},
             "kind": pr.get("kind") or "部品", "doc_type": hd.get("doc_type"), "doc_no": hd.get("doc_no"), "ocr": True, "profile": pr.get("_file"), "rv": RV} for it in items]


def ocr_doc(rel: str, supplier: str = "", date: str = "", orig_name: str = "", sha: str = "") -> list[dict]:
    """PDF の各ページを OCR(RapidOCR 日本語。AIトークンなし)して、【5】の読み取りと同じ仕組みで明細にする"""
    import sys
    import fitz
    import numpy as np
    from PIL import Image
    from . import read_profiles as rp
    from .market import SupplierBook, extract_page, load_process_config, page_text
    eng = _engine()
    book = SupplierBook.load()
    cfg = load_process_config()
    fn = from_filename(orig_name or Path(rel).name)
    fn_sup = book.match_filename(orig_name or Path(rel).name) if (orig_name or rel) else None
    out = []
    with opened(BUY / rel) as doc:
        for pno in range(len(doc)):
            with PDF:
                png = doc[pno].get_pixmap(dpi=200).tobytes("png")
            img = Image.open(io.BytesIO(png)).convert("RGB")
            res = eng(np.array(img))
            rows = []
            for box, txt, sc in zip(res.boxes if res.boxes is not None else [], res.txts or [], res.scores or []):
                xs = [float(p[0]) for p in box]; ys = [float(p[1]) for p in box]
                rows.append({"x0": round(min(xs)), "y0": round(min(ys)), "x1": round(max(xs)), "y1": round(max(ys)),
                             "cx": round(sum(xs) / 4), "cy": round(sum(ys) / 4), "text": str(txt), "score": round(float(sc), 3)})
            ocr = {"file": rel, "page": pno + 1, "w": img.width, "h": img.height, "rows": rows}
            text = page_text(ocr)
            pr = rp.profile_for(orig_name or Path(rel).name, text)      # 決まった読み方がある仕入先。ファイル名が日時だけの資料は、中の会社名で分かる(2026-12-24)
            if pr:
                hd, items = rp.read_page(ocr, pr)
                if items:
                    out += [{**x, "date": date or hd.get("date") or fn.get("date"), "file": rel, "sha": sha or None} for x in _profile_rows(items, hd, pr, pno + 1)]
                    continue
            sup = (book.match_text(text) if not supplier else None) or fn_sup
            guess = {}
            sup_name = supplier or (sup.name if sup and sup.name else "")
            if not sup_name and fn.get("phone"):          # 会社が分からない時は、ファイル名の電話番号を仕入先の推定に(後で正規化で会社名にそろえる)
                sup_name = f"電話 {fn['phone']}"
                guess["supplier"] = "ファイル名の電話番号"
            elif not supplier and not (sup and book.match_text(text)) and fn_sup:
                guess["supplier"] = "ファイル名の電話番号" if fn.get("phone") else "ファイル名"
            if not sup:
                from .market import _dummy_supplier
                sup = _dummy_supplier()                  # 会社の型が分からなくても、表の読み方で明細を探す
            dd = date or _date(text)
            if not dd and fn.get("date"):
                dd = fn["date"]
                guess["date"] = "ファイル名の日付(受け取った日)"
            from . import buy_format
            fm, fr = buy_format.pick(ocr, canon(sup_name)) if sup_name else (None, None)      # この会社のフォーマットを覚えていれば、それで読む(2026-12-26)
            if fm:
                out += [{**x, "supplier": canon(sup_name) or None, "date": dd, "file": rel, "sha": sha or None} for x in buy_format.to_rows(fm, fr, pno + 1)]
                continue
            from .market import _ensure_lines
            lines = _ensure_lines(ocr)
            for r in extract_page(ocr, sup, cfg) if sup else []:
                if not r.get("unit_price"):
                    continue
                if not r.get("drawing_no") or not r.get("size_text"):
                    fill = _from_line(lines, r)
                    for k, v in fill.items():
                        if v and not r.get(k):
                            r[k] = v
                sc = None
                if any(k in r for k in ("material_included", "machining_included")):
                    sc = {"material": bool(r.get("material_included")), "machining": bool(r.get("machining_included")),
                          "heat": bool(r.get("heat_included")), "surface": bool(r.get("surface_included"))}
                out.append({"drawing_no": r.get("drawing_no") or "", "name": r.get("name"), "size": r.get("size_text") or None, "grade": r.get("material_raw") or None, "qty": r.get("qty") or 1,
                            "unit_price": r.get("unit_price"), "supplier": canon(sup_name) or None,
                            "date": dd, "scope": sc, "file": rel, "page": pno + 1, "ocr": True, "sha": sha or None, "guess": guess or None})
            if not any(o.get("page") == pno + 1 for o in out):
                out.append({"drawing_no": "", "name": None, "qty": None, "unit_price": None, "supplier": canon(sup_name) or None, "date": dd,
                            "file": rel, "page": pno + 1, "ocr": True, "sha": sha or None, "guess": guess or None,
                            "unread": "明細を読めませんでした(資料を開いて入れてください)"})
    return out


_DNO_RE = re.compile(r"[A-Z]{1,4}\d{0,4}-[0-9A-Z]{1,8}(?:-[0-9A-Z]{1,8})*")
_SIZE_RE = re.compile(r"\d+(?:\.\d+)?\s*[φΦøt]?\s*[xX×*]\s*\d+(?:\.\d+)?(?:\s*[xX×*]\s*\d+(?:\.\d+)?)?\s*[Lφ]?")


def _from_line(lines: list, r: dict) -> dict:
    """明細の行(単価の数字がある OCR の1行)の左の方から、図番・サイズ・品名を拾う(表の読み取りが空にした時だけ)"""
    up = r.get("unit_price")
    pats = {f"{up:,}", f"{up}", f"{up:,}.00", f"{up}.00"} if isinstance(up, int) or float(up).is_integer() else {str(up)}
    for ln in lines:
        txt = unicodedata.normalize("NFKC", ln["text"]).replace(" ", " ")
        if not any(p in txt.replace(" ", "") for p in {x.replace(" ", "") for x in pats}):
            continue
        left = re.split(r"\b(ZnC|ZnB|ZnN|Ni|Cr|SUS|SS4|S45C)\w*|\s{2,}\d+\s*(ケ|個|本|枚|式)", txt)[0]
        left = re.sub(r"^\s*\d{1,2}\s+", "", left)            # 行の No.
        m = _DNO_RE.search(left.upper())
        sz = _SIZE_RE.search(left)
        return {"drawing_no": m.group(0) if m else None, "size_text": re.sub(r"\s+", "", sz.group(0)) if sz else None,
                "name": left.strip()[:60] or None}
    return {}


# ---------------------------------------------------------------- 図番との突き合わせ・要確認
_KNOWN: dict = {"at": 0.0, "map": {}, "busy": False}


def known_drawings() -> dict:
    """今アプリにある図面の図番 → その図面のフォルダ(解析済み索引 + 【2】【3】のフォルダ名)。
    NAS の全ページを開くと遅いので、フォルダの名前だけを見て5分覚えておく(2026-12-11)。
    5分を過ぎた時は、前の物をすぐ返して裏で作り直す(画面を待たせない。2026-12-22)"""
    import time as _t
    if _KNOWN["map"]:
        if _t.time() - _KNOWN["at"] >= 300 and not _KNOWN["busy"]:
            _KNOWN["busy"] = True
            threading.Thread(target=_known_build, daemon=True).start()
        return _KNOWN["map"]
    return _known_build()


def _known_build() -> dict:
    import os
    import time as _t
    from .paths import DATA
    from . import store
    out = {}
    try:
        for ln in (DATA / "db" / "解析済み索引.tsv").read_text(encoding="utf-8").splitlines()[1:]:
            c = ln.split("\t")
            if len(c) >= 2 and c[1].strip():
                out.setdefault(dno_key(c[1]), str(Path(c[-1]).parent.name))
    except OSError:
        pass
    for base in (store.WORK, store.DONE):
        try:
            for d in os.scandir(base):               # scandir は一覧と一緒に種類も分かる(1つずつ NAS に聞かない)
                if not d.is_dir() or d.name.startswith("_"):
                    continue
                out.setdefault(dno_key(d.name), d.name)
                for part in re.split(r"[_ .()（）]", d.name):
                    if len(part) >= 5:
                        out.setdefault(dno_key(part), d.name)
        except OSError:
            pass
    if out != _KNOWN["map"]:
        _KNOWN["ver"] = _KNOWN.get("ver", 0) + 1
    _KNOWN.update(at=_t.time(), map=out, busy=False)
    return out


def review_rows() -> list[dict]:
    """図番が今の図面に見つからない・読めなかった取り込みの行(人が図番を選ぶ)"""
    known = known_drawings()
    out = []
    for q in all_quotes():
        if q.get("origin") == "market" or q.get("ignored"):
            continue
        if q.get("kind") == "材料" and q.get("check", {}).get("ok", True) and not q.get("_key"):
            continue                                   # 材料の買値(図番なし)は要確認にしない
        if unsure(q) and q.get("_key") in known:
            out.append({**{k: v for k, v in q.items() if not k.startswith("_")}, "doc_url": doc_url(q)})
            continue
        if q.get("bulk") and not q.get("human_fields"):
            continue                                   # 【5】をまとめて読んだ古い資料は、図面が無くて普通(図面が入れば自動で「一致」になる)
        if not q.get("unit_price") or not q.get("_key") or q["_key"] not in known or not q.get("check", {}).get("ok", True):
            out.append({**{k: v for k, v in q.items() if not k.startswith("_")}, "doc_url": doc_url(q)})
    return out


_GR: dict = {}


def grade_in(text) -> str:
    """品名・サイズの文字に入っている材質(例「52S 切板」→ 52S、「304(NO1)切板」→ SUS304)。無ければ空(2026-12-24 ユーザー指示)"""
    t = str(text or "")
    if t not in _GR:
        from .market import detect_material
        raw = detect_material(t)[1]
        if raw == "304":
            raw = "SUS304"
        elif re.search(r"[0-9A-Z]", raw):               # 質別まで取る(A5052 → A5052P-H112)
            m = re.search(re.escape(raw) + r"[0-9A-Z]*(?:-[0-9A-Z]+(?:/[0-9][0-9A-Z]*)?)?", unicodedata.normalize("NFKC", t).upper())
            raw = m.group(0) if m else raw
        if len(_GR) > 50000:
            _GR.clear()
        _GR[t] = re.sub(r"\s+", "", raw)
    return _GR[t]


def _drawing_rows(have: set, unread: frozenset = frozenset()) -> list[dict]:
    """図面と見分けたページのうち、単価の行が無い物(手書きの単価など、OCR で明細にならなかった図面)。have = 行がある (資料, ページ)
    unread = まだ読んでいない資料: 図面かどうかに関係なく、全部のページを「解析前」で出す(2026-12-24 ユーザー指示)"""
    from . import buy_draw
    from .market import SupplierBook
    from . import buy5_batch
    out, book, names, now = [], None, {}, buy5_batch.files_now()
    all_quotes()
    ds = buy_draw.docs()
    for k, d in {**ds, **{k: {} for k in unread if k not in ds}}.items():
        pre = k in unread
        if k in _CACHE["dup"] or (now is not None and k not in now):         # 同じ中身の片方・もう無いファイル
            continue
        ps = [p for p in (range(1, (d.get("n") or 1) + 1) if pre else d.get("d") or []) if (k, p) not in have]
        if not ps:
            continue
        fn = from_filename(Path(k).name)
        who = fn.get("phone_digits") or fn.get("name_hint") or ""
        if who and who not in names:                   # ファイル名の頭(電話番号・会社名)ごとに1回だけ調べる
            book = book or SupplierBook.load()
            m, e = book.match_filename(Path(k).name), registered(sender(k))      # 取引先一覧で覚えた送り元が先(2026-12-24)
            names[who] = e["name"] if e else canon(m.name if m and m.name else sender(k))
        for p in ps:
            out.append({"id": f"d:{p}:{k}", "drawing_no": "", "supplier": names.get(who) or None, "date": fn.get("date"), "file": k, "page": p, "bulk": True,
                        "status": "解析前" if pre else "単価なし", **({"pre": True} if pre else {}), "guess": {"supplier": "ファイル名", "date": "ファイル名の日付(受け取った日)"}})
    return out


_LIST_KEYS = ("id", "status", "supplier", "supplier_raw", "drawing_no", "name", "grade", "size", "qty", "unit_price", "date", "file", "page", "bulk", "guess", "unread", "human_fields", "at", "origin", "fmt")


def list_rows() -> list[dict]:
    """取り込んだ見積の全部(画面の「解析済み」)と、単価の行が無い図面のページ、まだ読んでいない資料(pre =「解析前」)。状態: 一致(図面がある) / 要確認 / 図面なし / 単価なし / 使わない。表示用に全角半角をそろえる"""
    from . import buy5_batch, buy_draw
    known = known_drawings()
    out, have = [], set()
    for q in all_quotes():
        if q.get("origin") == "market":
            continue
        st = "使わない" if q.get("ignored") else ("一致" if q.get("unit_price") and q.get("_key") and q["_key"] in known else "要確認")
        if st == "要確認" and q.get("kind") == "材料" and not q.get("_key") and q.get("check", {}).get("ok", True):
            st = "材料"                                   # 材料の買値(シンクス等)。図番は無くてよい
        if st == "要確認" and str(q["id"]).startswith("dq:") and not q.get("unit_price"):
            st = "単価なし"                               # 図面のページに、仕入先などだけ入れた物
        if st == "一致" and unsure(q):
            st = "要確認"                                 # 図面はあるが、読んだ値をまだ人が見ていない
        elif st == "要確認" and q.get("bulk") and not q.get("human_fields"):
            st = "図面なし"                               # 【5】をまとめて読んだ物で、今の図面に合う図番が無い(2026-12-23)
        r = {k: q[k] for k in _LIST_KEYS if q.get(k) not in (None, "", [], {})}      # 画面で使う物だけ(空の欄は送らない。2026-12-24)
        if not r.get("grade") and not q.get("fmt") and "grade" not in (q.get("human_fields") or []):      # 覚えたフォーマットで読んだ行は、材質を推定で埋めない(2026-12-26)
            g = q.get("material") or grade_in(f"{q.get('name') or ''} {q.get('size') or ''}")
            if g:
                r.update(grade=g, guess={**(q.get("guess") or {}), "grade": "品名の文字から"} if not q.get("material") else q.get("guess"))
        if not q.get("drawing_no") and "drawing_no" not in (q.get("human_fields") or []) and (q.get("order_no") or q.get("item_no")):      # 図番が無い材料の見積は、注番か資料の No. を見せる(原価の照合には使わない)
            r.update(drawing_no=q.get("order_no") or f"{int(q['item_no']):02d}", guess={**(r.get("guess") or {}), "drawing_no": "お客様注番" if q.get("order_no") else "資料の No."})
        if q.get("fmt") and not (q.get("check") or {}).get("ok", True):
            r["why"] = " / ".join((q["check"].get("why") or [])[:2])
        if q.get("fmt"):
            r["seq"] = q.get("seq")
        r.update(id=q["id"], status=st, folder=known.get(q.get("_key") or ""))
        sc, src, sure = scope_of(q)
        r.update(scope_label=scope_label(sc), scope_sure=sure)
        have.add((q.get("file"), q.get("page") or 1))
        out.append(r)
    out += _drawing_rows(have, frozenset(buy5_batch.unread({f for f, _ in have})))
    ds, sent = buy_draw.docs(), buy_draw.sent()
    days: dict = {}
    for r in out:
        f, p = str(r.get("file") or ""), r.get("page") or 1
        r.update(doc_url=doc_url(r), supplier=unicodedata.normalize("NFKC", str(r.get("supplier") or "")) or None, file_label=unicodedata.normalize("NFKC", Path(f).name),
                 draw=p in ((ds.get(f) or {}).get("d") or ()) or None, pn=(ds.get(f) or {}).get("n") or None)
        if (r["pn"] or 0) > 1 and r.get("doc_url"):                          # 複数ページの資料は、そのページだけを開く(元のファイルは分けない)
            r["doc_url"] = r["doc_url"].split("#")[0] + f"&p={p}"
        s = sent.get((f, p))
        if s:
            r["sent"] = {k: s.get(k) for k in ("at", "by", "id")}
        if f not in days:                                # 受け取った日時(ファイル名)の新しい順。無ければ資料の日付、それも無ければ入れた日時(2026-12-24 ユーザー指示)
            days[f] = buy5_batch.stamp(Path(f).name) or r.get("date") or r.get("at") or ""
    out.sort(key=lambda r: (r.get("page") or 0, r.get("seq") or 0))      # 資料に書いてある順
    out.sort(key=lambda r: (days[str(r.get("file") or "")], r.get("file") or ""), reverse=True)
    return out


def page_counts(now: Optional[set]) -> dict:
    """ページ単位の数(2026-12-24 ユーザー指示: 複数ページの資料はページごとに1件)。now = 【5】に今あるファイル"""
    from . import buy_draw
    rows = view()["rows"]
    ds, dup = buy_draw.docs(), _CACHE["dup"]
    ks = set(now if now is not None else ds)
    n = {k: (ds.get(k) or {}).get("n") or 1 for k in ks}
    shown = {(r.get("file"), r.get("page") or 1) for r in rows}
    pre = len({(r["file"], r["page"]) for r in rows if r.get("pre")})
    total = sum(v for k, v in n.items() if k not in dup)
    return {"docs": sum(k not in dup for k in ks), "pages": total, "shown": len(shown), "pre": pre, "rest": max(0, total - len(shown)), "multi": sum(v > 1 for k, v in n.items() if k not in dup), "dup": sum(k in dup for k in ks), "dup_pages": sum(v for k, v in n.items() if k in dup),
            "wait": sum(k not in ds and k.lower().endswith(".pdf") for k in ks)}


_VIEW: dict = {"sig": None, "v": "", "rows": [], "sup": []}
_VIEW_LOCK = threading.Lock()


def view() -> dict:
    """画面用の一覧と仕入先。元のファイルが変わっていなければ、前に作った物をそのまま返す(2026-12-24 ユーザー指示)。{"v": 版, "rows", "sup"}"""
    import hashlib
    from . import buy5_batch, buy_draw
    with _VIEW_LOCK:
        known_drawings()
        sig = (_KNOWN.get("ver"), buy5_batch.files_ver(), *(fresh.mtime_ns(p) for p in (STORE, MARKET / "records.jsonl", SCOPE_EDIT, MARKET / "suppliers.csv", PROGRESS)), *buy_draw.sig())
        if _VIEW["sig"] != sig:
            rows, sup = list_rows(), supplier_table()
            ed, reg, pg = _scope_edits(), {}, {}
            for r in rows:                               # 取引先ごとのページの数・取引先一覧に無い送り主の印(2026-12-24 ユーザー指示)
                n = r.get("supplier") or ""
                if n not in reg:
                    reg[n] = bool(registered(n, ed))
                if not reg[n]:
                    r["noreg"] = True
                if not r.get("pre"):
                    pg.setdefault(nk(n) if reg[n] else None, set()).add((r.get("file"), r.get("page") or 1))
            for x in sup:
                x["n"] = len(pg.get(nk(x["name"]), ()))
            _VIEW["noreg"] = len(pg.get(None, ()))
            _VIEW.update(sig=sig, v=hashlib.md5(repr(sig).encode()).hexdigest()[:12], rows=rows, sup=sup)
        return dict(_VIEW)


def edit_many(qids: list, fields: dict) -> list[dict]:
    return edit_rows([(q, dict(fields)) for q in qids])


def pages_for(rows: list[dict]) -> list[str]:
    """見積の図番に合う図面のページID(そのフォルダのページ)"""
    from . import store
    known = known_drawings()
    out = set()
    for folder in {known[dno_key(r.get("drawing_no"))] for r in rows if dno_key(r.get("drawing_no")) in known}:
        for base in (store.WORK, store.DONE):
            d = base / folder
            if d.is_dir():
                out.update(p.stem for p in d.glob("*_p*.json"))
    return sorted(out)


# ---------------------------------------------------------------- 【5】の資料を、仕入先ごとの読み方で取り込む(2026-12-11 ユーザー指示)
DONE_DIR_NAME = "取込済"            # 読み終わった資料は 【5】仕入れ見積もり\取込済\<仕入先>\ へ移す(2重読みしない・進み具合が分かる)
PROGRESS = DB / "buy5_progress.jsonl"


def _safe(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|]', "_", str(name)).strip() or "不明"


def buy5_progress() -> dict:
    out = {}
    try:
        for ln in PROGRESS.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(ln)
                out[r["name"]] = r
            except (ValueError, KeyError):
                continue
    except OSError:
        pass
    return out


def buy5_waiting(prefix: str = "") -> list[Path]:
    """【5】の直下に残っている(まだ読んでいない)PDF"""
    pre = unicodedata.normalize("NFKC", prefix)
    return sorted(p for p in BUY.glob("*.pdf") if unicodedata.normalize("NFKC", p.name).startswith(pre))


def reread_buy5(src_name: str) -> dict:
    """取込済の資料を読み方で読み直す(読み方を直した後)。前の行は消して入れ直す。人が直した行(human_fields)は残す"""
    import fitz  # noqa: F401
    olds = [r for r in _load_store() if r.get("src_name") == src_name and r.get("origin") == "buy5"]
    if not olds:
        return {"status": "見つからない"}
    if any(r.get("human_fields") for r in olds):
        return {"status": "人が直した行があるので読み直さない"}
    path = BUY / olds[0]["file"]
    add_rows([{"id": r["id"], "deleted": True} for r in olds], "読み直し")
    return import_buy5_file(path, move=False, force=True, rel=olds[0]["file"])


def import_buy5_file(path: Path, move: bool = True, force: bool = False, rel: str = "") -> dict:
    """1つの資料を、読み方ファイルで読んで db/buy_quotes.jsonl に入れ、取込済\\<仕入先>\\ へ移す"""
    import os
    from . import read_profiles as rp
    import fitz
    data = path.read_bytes()
    sha = file_sha(data)
    pr = rp.profile_for(path.name)
    res = {"name": path.name, "sha": sha, "at": datetime.now().isoformat(timespec="seconds")}
    if not pr:
        return {**res, "status": "読み方なし"}
    if sha in imported_sha() and not force:
        res["status"] = "取り込み済み(同じ中身)"
    else:
        with PDF, fitz.open(path) as d:
            n = d.page_count
        rows, heads = [], []
        for pg in range(1, n + 1):
            hd, items = rp.read_page(rp.ocr_page(path, pg), pr)
            heads.append(hd)
            for k, it in enumerate(items, 1):
                rows.append({"id": f"b5:{sha[:12]}:{pg}:{k}", "page": pg, **{x: it.get(x) for x in (
                    "drawing_no", "name", "size", "dims", "qty", "unit_price", "amount", "material", "grade", "process", "note",
                    "order_no", "due", "tolerance", "item_no", "ask", "shape")}, "check": {"ok": it["ok"], "why": it.get("check_why") or []}})
        date = next((h["date"] for h in heads if h.get("date")), None) or from_filename(path.name).get("date")
        total = next((h["total"] for h in heads if h.get("total")), None)
        s = sum(r.get("amount") or 0 for r in rows)
        doc_ok = total is not None and total == s
        sup = canon(pr["name"]) or pr["name"]
        folder = f"{DONE_DIR_NAME}/{_safe(sup)}"
        rel = rel or (f"{folder}/{path.name}" if move else path.name)
        meta = {"supplier": sup, "supplier_raw": pr["name"], "date": date, "doc_type": next((h.get("doc_type") for h in heads if h.get("doc_type")), None),
                "doc_no": next((h.get("doc_no") for h in heads if h.get("doc_no")), None), "doc_total": total, "doc_total_ok": doc_ok,
                "scope": {k: bool(pr.get("scope", {}).get(k)) for k in SCOPE_KEYS}, "kind": pr.get("kind") or "部品",
                "file": rel, "src_name": path.name, "sha": sha, "ocr": True, "profile": pr.get("_file"), "origin": "buy5"}
        if not rows:
            rows = [{"id": f"b5:{sha[:12]}:0:0", "page": 1, "unread": "明細を読めませんでした(資料を開いて入れてください)", "check": {"ok": False, "why": ["明細が読めない"]}}]
        for r in rows:
            r.update(meta)
            if total is None and r["check"]["ok"]:
                r["check"]["why"] = r["check"]["why"] + ["資料の合計は読めなかった(明細の検算はOK)"]
            elif not doc_ok and r["check"]["ok"]:
                r["check"] = {"ok": False, "why": [f"明細の合計({s:,}) と 資料の合計({total:,})が合わない"]}
        add_rows(rows, "【5】取込")
        res.update(status="取込済" if all(r["check"]["ok"] for r in rows) else "要確認", rows=len(rows),
                   ng=sum(not r["check"]["ok"] for r in rows), supplier=sup, file=rel, doc_ok=doc_ok)
    if move:
        dst = BUY / (res.get("file") or f"{DONE_DIR_NAME}/{_safe(canon(pr['name']) or pr['name'])}/{path.name}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            dst = dst.with_name(f"{dst.stem}_{sha[:6]}{dst.suffix}")
        os.replace(path, dst)
        res["moved_to"] = str(dst.relative_to(BUY)).replace("\\", "/")
    with _LOCK:
        with PROGRESS.open("a", encoding="utf-8") as f:
            f.write(json.dumps(res, ensure_ascii=False) + "\n")
    return res
