"""丸棒の在庫の管理表(2026-12-25 ユーザー指示)。材料価格表(stock.py)の棒ごとに、通常の本数・今の本数・手配日などを持つ

- db/stock_items.json: {"top": トップに出す, "calc": 計算に反映, "items": {"S45C|20": {...}}, "use": {ページID: {"state": plan/used, ...}}}
- 「トップに出す」「計算に反映」のチェックが無い間は、画面にも計算にも出ない
- 図面で使う量は、見積の計算(在庫の棒を使った図面)から出す。見積しただけの物は数えず、人が「使う予定」「使った」にした物だけ数える
- 計算に反映 = 今の本数が 0 の棒は「在庫なし」として、次に太い棒か重さの計算にする(本数を入れていない棒は、在庫ありとみなす)"""
from __future__ import annotations

import io
import json
import re
import threading
import unicodedata
from datetime import datetime
from typing import Optional

from .paths import DB

FILE = DB / "stock_items.json"
_LOCK = threading.RLock()
_C: dict = {"sig": None, "val": {}}
NUM = ("normal", "count", "low", "order_n")
TXT = ("ordered", "due", "memo")
LABEL = {"normal": "通常ストック(本)", "count": "今の本数", "low": "手配する本数の目安", "ordered": "手配日", "order_n": "手配した本数", "due": "入荷予定日", "memo": "メモ"}
STATES = {"": "見積だけ", "plan": "使う予定", "used": "使った"}


def _first() -> dict:
    """まだ何も入れていない時: 価格表の参考例の棒に、参考の本数を入れて見せる(計算には、チェックするまで使わない)"""
    from . import stock
    from .stock_example import counts
    ref, ex = {stock.item_key(x) for x in stock.shown()["items"] if x.get("ref")}, counts()
    return {"top": False, "calc": False, "items": {k: dict(v) for k, v in ex.items() if k in ref}, "use": {}}


def load() -> dict:
    try:
        st = FILE.stat()
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        return _first()
    with _LOCK:
        if _C["sig"] != sig:
            try:
                _C.update(val={"top": False, "calc": False, "items": {}, "use": {}, **json.loads(FILE.read_text(encoding="utf-8"))}, sig=sig)
            except (OSError, ValueError):
                pass
        return _C["val"] or {"top": False, "calc": False, "items": {}, "use": {}}


def _save(v: dict) -> None:
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(v, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(FILE)
    _C["sig"] = None


def flags(top: bool, calc: bool) -> None:
    with _LOCK:
        v = load()
        if (v["top"], v["calc"]) != (top, calc):
            _save({**v, "top": top, "calc": calc})


def empty() -> list:
    v = load()
    return sorted(k for k, i in v["items"].items() if i.get("count") is not None and i["count"] <= 0) if v["calc"] else []


def _clean(field: str, x):
    s = unicodedata.normalize("NFKC", str(x.strftime("%Y-%m-%d") if hasattr(x, "strftime") else x if x is not None else "")).strip()
    if not s:
        return None
    if field in NUM:
        try:
            n = float(s.replace(",", "").replace("本", ""))
        except ValueError:
            raise ValueError(f"{LABEL[field]}は数字で入れてください: {s}") from None
        if not 0 <= n < 100000:
            raise ValueError(f"{LABEL[field]}に入れられない数です: {s}")
        return int(n) if n == int(n) else round(n, 2)
    if field == "memo":
        return s[:200]
    m = re.fullmatch(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?(?: .*)?", s)
    try:
        return datetime(*map(int, m.groups())).strftime("%Y-%m-%d")
    except (AttributeError, ValueError):
        raise ValueError(f"{LABEL[field]}は 2026-12-25 の形で入れてください: {s}") from None


def _new(key: str, vals: dict) -> dict:
    if not re.fullmatch(r"[^|]{1,30}\|[0-9.]{1,8}(\|[^|]{1,20})?", key or ""):
        raise ValueError("棒の指定が正しくありません")
    return {f: _clean(f, vals[f]) for f in (*NUM, *TXT) if f in vals}


def put(key: str, vals: dict, by: str = "") -> dict:
    return _put({key: _new(key, vals)}, by)[key]


def _put(news: dict, by: str) -> dict:
    with _LOCK:
        v = load()
        items = dict(v["items"])
        for key, new in news.items():
            items[key] = {**{k: x for k, x in {**(items.get(key) or {}), **new}.items() if x is not None}, "at": datetime.now().isoformat(timespec="seconds"), "by": by}
        _save({**v, "items": items})
        return items


def use(pid: str, state: str, bars: Optional[list], by: str = "") -> dict:
    """図面を「使う予定」「使った」「見積だけ」に。「使った」は今の本数から引き、戻した時は足し戻す"""
    if state not in STATES:
        raise ValueError("状態が正しくありません")
    with _LOCK:
        v = load()
        items, us, old = dict(v["items"]), dict(v["use"]), v["use"].get(pid) or {}
        for k, n in (old.get("took") or {}).items():
            if (items.get(k) or {}).get("count") is not None:
                items[k] = {**items[k], "count": round(items[k]["count"] + n, 2)}
        us.pop(pid, None)
        if state:
            if not bars:
                raise ValueError("この図面は、在庫の丸棒を使う計算になっていません")
            took = {}
            for b in bars if state == "used" else []:
                n = need(b)
                if n is not None and (items.get(b["key"]) or {}).get("count") is not None:
                    n = min(n, items[b["key"]]["count"])
                    items[b["key"]] = {**items[b["key"]], "count": round(items[b["key"]]["count"] - n, 2)}
                    took[b["key"]] = round(took.get(b["key"], 0) + n, 2)
            us[pid] = {"state": state, "at": datetime.now().isoformat(timespec="seconds"), "by": by, "bars": bars, **({"took": took} if took else {})}
        _save({**v, "items": items, "use": us})
        return us.get(pid) or {}


def need(b: dict) -> Optional[float]:
    """使う本数(端数あり)。定尺が入っていなければ None"""
    return round(b["qty"] / b["per_bar"], 2) if b.get("per_bar") else None


def view(rows: list) -> dict:
    """在庫のページ用。rows = 一覧の行(store.summary)"""
    from . import stock
    s, v = stock.shown(), load()
    out: dict = {stock.item_key(x): {"grade": x["grade"], "spec": x.get("spec") or "", "dia": float(x["dia"]), "price": x["price"], "unit": stock.UNITS[x["unit"]], "bar_mm": x.get("bar_mm")} for x in s["items"] if x.get("price")}
    for k, i in v["items"].items():
        g, d, sp = (k.split("|") + [""])[:3]
        if k not in out and i.get("memo") != "参考例":
            out[k] = {"grade": g, "spec": sp, "dia": float(d), "price": None, "unit": "", "bar_mm": None}      # 価格表から外した棒も、数は残して見せる
    for k, x in out.items():
        x.update(key=k, **{f: (v["items"].get(k) or {}).get(f) for f in (*NUM, *TXT)}, uses=[], plan=0.0, plan_mm=0)
    seen = set()
    for r in rows:
        u = v["use"].get(r["id"]) or {}
        for b in (u.get("bars") if u.get("state") == "used" else None) or r.get("bars") or []:
            x = out.get(b["key"])
            if not x:
                continue
            seen.add(r["id"])
            n = need(b)
            x["uses"].append({"id": r["id"], "drawing_no": r.get("drawing_no"), "part_name": r.get("part_name"), "customer": r.get("customer"), "qty": b.get("qty"), "len": b.get("len"),
                              "need_mm": b.get("need_mm"), "need": n, "input_at": r.get("input_at"), "state": u.get("state") or ""})
            if u.get("state") == "plan":
                x["plan"] = round(x["plan"] + (n or 0), 2)
                x["plan_mm"] += b.get("need_mm") or 0
    for x in out.values():
        x["left"] = None if x["count"] is None else round(x["count"] - x["plan"], 2)
        x["warn"] = bool(x["left"] is not None and (x["left"] < 0 or (x["low"] is not None and x["left"] <= x["low"])) and not x["ordered"])
        x["uses"].sort(key=lambda u: (u["state"] != "plan", u["state"] != "used", str(u["input_at"] or "")), reverse=False)
    return {"top": v["top"], "calc": v["calc"], "on": bool(s.get("on")), "rows": sorted(out.values(), key=lambda x: (x["grade"], x["dia"], x["spec"]))}


HEAD = ["材質", "規格", "直径φ", *[LABEL[f] for f in ("normal", "count", "low", "ordered", "order_n", "due", "memo")]]
FIELDS = ("normal", "count", "low", "ordered", "order_n", "due", "memo")


def to_xlsx(rows: list) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = "材料在庫"
    ws.append(["黄色の所を書き換えて「Excelで入力」。空欄は変えません(消す時は - を入れる)"])
    ws.append(HEAD)
    for x in rows:
        ws.append([x["grade"], x["spec"] or None, x["dia"], *[x.get(f) for f in FIELDS]])
    for r in ws.iter_rows():
        for c in r:
            c.font = Font(name="Meiryo UI", size=10, bold=c.row == 2, color="FFFFFF" if c.row == 2 else "000000")
            if c.row == 2:
                c.fill = PatternFill("solid", fgColor="2F5FD0")
            elif c.row > 2 and c.column > 3:
                c.fill = PatternFill("solid", fgColor="FFF7D6")
    for c, w in zip("ABCDEFGHIJ", (12, 12, 9, 17, 11, 21, 13, 15, 13, 40)):
        ws.column_dimensions[c].width = w
    ws.freeze_panes = "D3"
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def import_xlsx(data: bytes, by: str = "") -> dict:
    from openpyxl import load_workbook
    from .stock import item_key, spec_key
    try:
        ws = load_workbook(io.BytesIO(data), data_only=True).worksheets[0]
    except Exception:  # noqa: BLE001
        raise ValueError("Excel(.xlsx)として読めません") from None
    news, bad = {}, []
    rows = list(ws.iter_rows(values_only=True))
    h = next((i for i, r in enumerate(rows) if r and str(r[0] or "").strip() == "材質"), None)
    if h is None:
        raise ValueError("「材質」の見出しの行が見つかりません。「Excelで書き出す」で作った形のまま入れてください")
    col = {str(x or "").strip(): i for i, x in enumerate(rows[h])}
    if "直径φ" not in col:
        raise ValueError("「直径φ」の列が見つかりません")
    for i, r in enumerate(rows[h + 1:], h + 2):
        if not r or not r[0] or r[col["直径φ"]] in (None, ""):
            continue
        try:
            vals = {f: None if str(r[col[LABEL[f]]]).strip() in ("-", "ー") else r[col[LABEL[f]]] for f in FIELDS if LABEL[f] in col and r[col[LABEL[f]]] not in (None, "")}
            if vals:
                k = item_key({"grade": str(r[0]).strip(), "dia": r[col["直径φ"]], "spec": spec_key(r[col["規格"]]) if "規格" in col else ""})
                news[k] = _new(k, vals)
        except (ValueError, TypeError) as ex:
            bad.append(f"{i}行目: {ex}")
    if news:
        _put(news, by)
    return {"saved": len(news), "bad": bad[:20]}
