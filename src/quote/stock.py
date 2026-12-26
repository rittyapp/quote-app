"""在庫の丸棒の価格表と、旋盤の設定(2026-12-25 ユーザー指示)

材料屋(白銅・シンクス)から買わない会社のため: 棒の価格表を画面か Excel で入れて、材料費に使う。
- 1行 = 1種類の棒(材質 + 規格 + 直径)。定尺・価格・使えない端・切断しろ・時間は行ごとに違ってよい(2026-12-26 ユーザー指示)
- 何も保存していない時は、参考例(stock_example.py)を画面に出す。計算には、保存して「使う」にチェックするまで使わない
- db/stock.json(会社の値。配布しない)。前の状態は db/stock_keep/ に 50 回分
- 使う棒 = 仕上がりの直径 + 取り代 以上で、価格が入っている一番細い物。規格が違う物が並ぶ時は、その中で1個の材料費が安い方。価格が空欄 = 在庫なし
- 「長い軸はミガキ棒のまま使う」: 仕上がりの直径と同じ棒があれば、外径を削らない(材料は同じ直径、外径加工は端面だけ)
- 在庫で決まらない時は、今までと同じ(材料屋の値段 → 重さの計算)。「白銅・シンクスを使わない」なら重さの計算
人が図面に入れた材料費・人が選んだ材料屋は、在庫より優先"""
from __future__ import annotations

import io
import json
import math
import re
import threading
import unicodedata
from datetime import datetime
from typing import Optional

from .paths import DB

FILE = DB / "stock.json"
KEEP = DB / "stock_keep"
_LOCK = threading.RLock()
_C: dict = {"sig": None, "val": {}}
UNITS = {"m": "円/m", "bar": "円/本", "kg": "円/kg"}
SPECS = ["h9", "h8", "h7", "h6", "g6", "f8", "h10", "h11", "±0.1", "±0.05", "引抜", "ピーリング", "黒皮", "押出"]       # 規格の候補(自由に入れてよい)
SKIN = {"黒皮": 3.0, "ピーリング": 2.0}                     # 外側を余分に削る棒の、直径の取り代の下限
EXTRA = ("end_mm", "kerf_mm", "cut_min", "setup_min")        # 使えない端の長さ・切断しろ・切断の分(1個)・段取りの分(1回)
DEFAULT = {"lathe": False, "on": False, "since": None, "no_suppliers": False, "dia_add": 1.0, "len_add": 8.0, "cut_yen": 0, "min_yen": 0, "max_dia": None,
           "migaki": {"on": False, "ld": 5.0, "steps": False}, "items": []}


def load() -> dict:
    """保存した設定。無ければ {}(= 今までの計算のまま)"""
    try:
        st = FILE.stat()
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    with _LOCK:
        if _C["sig"] != sig:
            try:
                _C.update(val=json.loads(FILE.read_text(encoding="utf-8")), sig=sig)
            except (OSError, ValueError):
                return _C["val"]
        return _C["val"]


FIRST = DB / "first_mode.txt"          # 「旋盤モード」の初期設定から入れた時の印(中身は lathe)


def first_run() -> bool:
    """旋盤モードの初期設定から入れたアプリの、最初の起動: 旋盤モード・参考例の材料価格表・みがき棒の設定・旋盤の補正値を入れる(2026-12-26 ユーザー指示)。もう設定がある時は変えない"""
    try:
        lathe = FIRST.read_text(encoding="utf-8-sig").strip() == "lathe"
    except (OSError, ValueError):
        return False
    done = False
    if lathe and not FILE.exists():
        from .stock_example import items
        save({"lathe": True, "on": True, "no_suppliers": True, "migaki": {"on": True, "ld": 3, "steps": True}, "items": items()}, "初期設定")
        from . import corr_book
        corr_book.start_lathe()
        print("旋盤モードで始めます(設定 → 旋盤 と 補正値 で変えられます)")
        done = True
    FIRST.unlink(missing_ok=True)
    return done


def no_suppliers() -> bool:
    return bool(load().get("no_suppliers"))


def _num(v, lo=0.0, hi=1e8) -> Optional[float]:
    s = unicodedata.normalize("NFKC", str(v if v is not None else "")).replace(",", "").replace("円", "").replace("φ", "").strip()
    if not s:
        return None
    try:
        x = float(s)
    except ValueError:
        raise ValueError(f"数字で入れてください: {v}") from None
    if not (lo <= x <= hi) or math.isnan(x):
        raise ValueError(f"入れられない値です: {v}")
    return int(x) if x == int(x) else round(x, 3)


def key(d) -> str:
    return f"{float(d):g}"


def spec_key(x) -> str:
    s = unicodedata.normalize("NFKC", str(x or "")).strip().replace("|", "/").replace("+-", "±").replace("+/-", "±")[:20]
    return s.lower() if re.fullmatch(r"[A-Za-z]{1,2}\d{1,2}", s) else s


def item_key(x: dict) -> str:
    """棒の名前。在庫表と同じ(規格が無い棒は 材質|直径)"""
    return f"{x['grade']}|{key(x['dia'])}" + (f"|{x['spec']}" if x.get("spec") else "")


def rows(s: dict) -> list:
    """棒の一覧。前の形(材質ごとに価格を持つ grades)は、その場で1行ずつに直す"""
    if s.get("items") is not None or not s.get("grades"):
        return s.get("items") or []
    out, by = [], s.get("by_size") or {}
    for g in s["grades"]:
        for d, y in (g.get("prices") or {}).items():
            o = by.get(d) or {}
            if g.get("max_dia") and float(d) > float(g["max_dia"]):
                continue
            out.append({"grade": g.get("grade"), "spec": "", "dia": d, "unit": g.get("unit") or "m", "price": y, **{k: g.get(k) for k in EXTRA}, "bar_mm": o.get("bar_mm") or g.get("bar_mm"),
                        "as_is": g.get("migaki") is not False, **({"cut_min": o["cut_min"]} if o.get("cut_min") is not None else {})})
    return out


def _item(x: dict, cat) -> dict:
    raw = str(x.get("grade") or "").strip()
    hit = cat.grade(raw) if cat.density(raw) is None else None
    code = hit.code if hit and hit.code else raw
    name = f"{raw} {x.get('spec') or ''} φ{x.get('dia') if x.get('dia') is not None else ''}"
    if not raw or cat.density(code) is None:
        raise ValueError(f"{name}: 材質「{raw}」が、アプリの材質の一覧にありません")
    try:
        d = _num(x.get("dia"), 0.05, 1000)
        v = {k: _num(x.get(k), 0, 20000) for k in ("bar_mm", *EXTRA)}
        y = _num(x.get("price")) or None
    except ValueError as ex:
        raise ValueError(f"{name}: {ex}") from None
    if not d:
        raise ValueError(f"{name}: 直径を入れてください")
    unit = x.get("unit") if x.get("unit") in UNITS else "bar"
    v["bar_mm"] = v["bar_mm"] or None
    if y and unit == "bar" and not v["bar_mm"]:
        raise ValueError(f"{name}: 「円/本」の時は、定尺(mm)を入れてください")
    if v["bar_mm"] and (v["end_mm"] or 0) >= v["bar_mm"]:
        raise ValueError(f"{name}: 使えない端が、定尺より長くなっています")
    sp = spec_key(x.get("spec"))
    return {"grade": code, "spec": sp, "dia": d, "unit": unit, "bar_mm": v["bar_mm"], "price": y, **{k: v[k] for k in EXTRA}, "as_is": bool(x["as_is"]) if x.get("as_is") is not None else sp not in ("押出", *SKIN),
            "memo": str(x.get("memo") or "").strip()[:100], "ref": bool(x.get("ref"))}


def clean(b: dict) -> dict:
    """画面・Excel から来た値をそろえる。直せない所は ValueError"""
    from .normalize import Catalog
    cat, m = Catalog(), b.get("migaki") or {}
    n = lambda k, d, src=b: d if (x := _num(src.get(k))) is None else x           # noqa: E731
    out = {"lathe": bool(b.get("lathe")), "on": bool(b.get("on")), "since": str(b["since"])[:19] if b.get("since") else None, "no_suppliers": bool(b.get("no_suppliers")),
           "dia_add": n("dia_add", 1.0), "len_add": n("len_add", 8.0), "cut_yen": n("cut_yen", 0), "min_yen": n("min_yen", 0), "max_dia": _num(b.get("max_dia")) or None,
           "migaki": {"on": bool(m.get("on")), "ld": n("ld", 5.0, m), "steps": bool(m.get("steps"))}, "items": []}
    seen: set = set()
    for x in rows(b)[:5000]:
        if not str(x.get("grade") or "").strip() and x.get("dia") in (None, ""):
            continue
        i = _item(x, cat)
        if item_key(i) in seen:
            raise ValueError(f"{i['grade']} {i['spec']} φ{key(i['dia'])} の行が2つあります。片方を消すか、規格の名前を変えてください")
        seen.add(item_key(i))
        out["items"].append(i)
    return out


def save(b: dict, by: str = "") -> dict:
    if b.get("since") == "new":                 # 「これから入れる図面だけ」= 保存した時から
        b = {**b, "since": datetime.now().isoformat(timespec="seconds")}
    v = {**clean(b), "at": datetime.now().isoformat(timespec="seconds"), "by": by}
    with _LOCK:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        KEEP.mkdir(parents=True, exist_ok=True)
        t = json.dumps(v, ensure_ascii=False, indent=1)
        tmp = FILE.with_suffix(".tmp")
        tmp.write_text(t, encoding="utf-8")
        tmp.replace(FILE)
        (KEEP / f"{datetime.now():%Y%m%d-%H%M%S}.json").write_text(t, encoding="utf-8")
        for f in sorted(KEEP.glob("*.json"))[:-50]:
            try:
                f.unlink()
            except OSError:
                pass
        _C["sig"] = None
    return v


def history() -> list:
    out = []
    for f in sorted(KEEP.glob("*.json"), reverse=True) if KEEP.exists() else []:
        try:
            v = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append({"id": f.stem, "at": v.get("at"), "by": v.get("by"), "n": sum(1 for x in rows(v) if x.get("price"))})
    return out


def past(hid: str) -> dict:
    f = KEEP / f"{hid}.json"
    if not re.fullmatch(r"[0-9-]{10,20}", hid or "") or not f.is_file():
        raise ValueError("その控えが見つかりません")
    v = json.loads(f.read_text(encoding="utf-8"))
    return {**v, "items": rows(v)}


def shown() -> dict:
    """画面・Excel・在庫のページに出す価格表。まだ何も保存していない時は参考例"""
    from .stock_example import items
    v = load()
    return {**DEFAULT, **v, "items": rows(v) if v else items()}


def view() -> dict:
    from .normalize import Catalog
    from . import stock_items
    from .stock_example import items
    v = load()
    cat = Catalog()
    return {**shown(), "saved": bool(v), "flags": {k: stock_items.load()[k] for k in ("top", "calc")}, "history": history(), "names": list(cat.materials["materials"]), "specs": SPECS, "example": items()}


# ---------------------------------------------------------------- 計算
def current() -> dict:
    """計算に使う設定。在庫の本数を計算に使う時は、0本の棒を外す"""
    s = load()
    if not s:
        return {}
    from . import stock_items
    e = stock_items.empty()
    return {**s, "empty": e} if e else s


def _applies(s: dict, rec: dict) -> bool:
    t = str((rec.get("provenance") or {}).get("input_at") or (rec.get("provenance") or {}).get("processed_at") or "")
    return not s.get("since") or t >= s["since"]


def _round(rec: dict) -> Optional[tuple]:
    d = rec.get("dimensions") or {}
    try:
        D, L = float(d.get("diameter_mm") or 0), float(d.get("length_mm") or 0)
    except (TypeError, ValueError):
        return None
    return (D, L) if D > 0 and L > 0 and (rec.get("material") or {}).get("supply_code") != "PIPE" else None


def _have(s: dict, rec: dict) -> list:
    """この図面の材質で、価格があって在庫が 0 ではない棒"""
    g, lim, no = (rec.get("material") or {}).get("grade"), float(s.get("max_dia") or 1e9), s.get("empty") or ()
    return [x for x in rows(s) if x["grade"] == g and x.get("price") and float(x["dia"]) <= lim and item_key(x) not in no]


def _fit(t) -> Optional[tuple]:
    """「h7」「φ20 g6」→ ("h", 7)。軸のはめあいだけ"""
    m = re.search(r"(?<![A-Za-z])([d-h]|js|[k-p])\s?(\d{1,2})(?![\d.])", unicodedata.normalize("NFKC", str(t or "")))
    return (m[1], int(m[2])) if m else None


def _as_is_bars(s: dict, rec: dict, D: float) -> list:
    """外径を削らずに使える棒。図面にはめあい(h7 など)がある時は、同じ記号で同じか、より細かい規格の棒だけ"""
    f = _fit((rec.get("dimensions") or {}).get("tolerance"))
    out = []
    for x in _have(s, rec):
        if x.get("as_is") is False or key(x["dia"]) != key(D):
            continue
        b = _fit(x.get("spec"))
        if (f and x.get("spec") and not (b and b[0] == f[0] and b[1] <= f[1])) or (rec.get("precision_class") == "precision" and not (f and b)):
            continue
        out.append(x)
    return out


def as_is(est, rec: dict) -> bool:
    """長い軸で、みがき棒の外径をそのまま使えるか"""
    s = getattr(est, "stock", None) or {}
    m, dl = s.get("migaki") or {}, _round(rec)
    if not m.get("on") or not dl or not _applies(s, rec) or rec.get("process_main") not in ("lathe", "lathe+mill"):
        return False
    D, L = dl
    f = rec.get("features") or {}
    if L / D < float(m.get("ld") or 5) or f.get("grind_cyl_count") or rec.get("precision_class") == "ultra" or (f.get("step_count") and not m.get("steps")):
        return False                                            # 短い・円筒研削や精密な外径・段付きは、外径を削る
    if s.get("on"):
        if rec.get("precision_class") == "precision" and f.get("step_count"):
            return False                                        # 公差がどの段の物か分からない
        return bool(_as_is_bars(s, rec, D))
    return rec.get("precision_class") != "precision" and D in [float(x) for x in est.rules["stock"]["round_std_mm"]]          # 価格表を使わない時は、規格の直径


def _cost(est, s: dict, x: dict, L: float, qty: int) -> Optional[dict]:
    """棒 x で長さ L を作る時の材料費(1個)。定尺に入らない長さは None"""
    d, p, unit = float(x["dia"]), float(x["price"]), x.get("unit") or "bar"
    ln = L + float(s.get("len_add") or 0) + float(x.get("kerf_mm") or 0)
    kg = math.pi / 4 * d * d * ln / 1000 * float(est.cat.density(x["grade"]) or 0) / 1000
    bar = float(x.get("bar_mm") or 0)
    use = bar - float(x.get("end_mm") or 0)                      # 1本のうち使える長さ
    if bar and ln > use:
        return None
    k = bar / use if bar else 1.0                               # 使えない端の分も、1個ずつに割り振る
    body = p * ln / 1000 * k if unit == "m" else p * ln / use if unit == "bar" else p * kg * k
    per = int(use // ln) if bar else None
    sp = x.get("spec") or ""
    return {"yen": round(max(body + float(s.get("cut_yen") or 0), float(s.get("min_yen") or 0))), "dia": d, "len": round(ln, 1), "kg": round(kg, 4), "price": p, "unit": UNITS[unit], "grade": x["grade"], "bar_mm": bar or None, "per_bar": per,
            "bars": math.ceil(qty / per) if per else None, "qty": qty, "need_mm": round(ln * qty), "cut_min": x.get("cut_min"), "setup_min": x.get("setup_min"), "cut_yen": s.get("cut_yen") or 0, **({"spec": sp} if sp else {}), **({"ref": True} if x.get("ref") else {}), "_y": body}


def material(est, rec: dict, qty: int = 1) -> Optional[dict]:
    """在庫の棒で作る時の材料費(1個)と、qty 個に要る本数。在庫で作れない時は None"""
    s, dl = getattr(est, "stock", None) or {}, _round(rec)
    if not s.get("on") or not dl or not _applies(s, rec):
        return None
    D, L = dl
    raw = as_is(est, rec)
    add = float(s.get("dia_add") or 0)
    can = _as_is_bars(s, rec, D) if raw else [x for x in _have(s, rec) if float(x["dia"]) >= D + max(add, SKIN.get(x.get("spec") or "", 0)) - 1e-6]
    best: dict = {}
    for x in sorted(can, key=lambda x: float(x["dia"])):        # 規格ごとに、入る中で一番細い棒
        c = _cost(est, s, x, L, qty) if (x.get("spec") or "") not in best else None
        if c:
            best[x.get("spec") or ""] = c
    if not best:
        return None
    c = min(best.values(), key=lambda c: (c["_y"], c["dia"]))
    c.pop("_y")
    return {**c, "as_is": raw, "label": f"在庫 φ{key(c['dia'])}" + (f" {c['spec']}" if c.get("spec") else "") + ("(みがき棒のまま)" if raw else "") + ("・参考例の価格" if c.get("ref") else "")}


def cutting(est, rec: dict) -> list:
    """材料取りの時間 [(名前, 段取りの分, 切断の分, 1製品の数)]。材料表に分を入れた材質だけ"""
    s, adj = getattr(est, "stock", None) or {}, rec.get("adjust") or {}
    if not s.get("on") or adj.get("material_source") or adj.get("material_supplier"):
        return []
    from . import multi
    ps = multi.parts(rec)
    out = []
    for r, n in [({**multi.sub(rec, p), "provenance": rec.get("provenance"), "process_main": None}, int(p.get("qty") or 1)) for p in ps if p.get("shape") == "round"] if ps else [(rec, 1)]:
        m = material(est, r)
        if m and (m["setup_min"] or m["cut_min"]):
            out.append((f"φ{key(m['dia'])} {m['grade']}" + (f" {m['spec']}" if m.get("spec") else ""), float(m["setup_min"] or 0), float(m["cut_min"] or 0), n))
    return out


# ---------------------------------------------------------------- Excel
COLS = [("材質", "grade", 12), ("規格", "spec", 12), ("直径φ", "dia", 9), ("定尺(mm)", "bar_mm", 11), ("価格", "price", 12), ("単位", "unit", 9), ("使えない端(mm)", "end_mm", 15), ("切断しろ(mm)", "kerf_mm", 13),
        ("切断(分/個)", "cut_min", 12), ("段取り(分/回)", "setup_min", 13), ("外径そのまま", "as_is", 13), ("メモ", "memo", 34)]


def to_xlsx(v: dict) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.worksheet.datavalidation import DataValidation
    wb = Workbook()
    ws = wb.active
    ws.title = "材料価格表"
    ws.append(["1行に1種類の棒を入れます(材質・規格・直径の組み合わせ)。行は自由に足せます・消せます。価格が空欄の棒は「在庫なし」です。単位は 円/本・円/m・円/kg、外径そのまま は ○ か ×(長い軸で外径を削らずに使ってよい棒)。"])
    ws.append([c[0] for c in COLS])
    rs = rows(v)
    for x in rs:
        ws.append([UNITS[x["unit"]] if k == "unit" else ("×" if x.get("as_is") is False else "○") if k == "as_is" else float(x["dia"]) if k == "dia" else x.get(k) for _, k, _ in COLS])
    end = ws.max_row + 200                                      # 足す行の分も、色と選択肢を付けておく
    line, yel = Border(bottom=Side(style="thin", color="DDDDDD"), right=Side(style="thin", color="DDDDDD")), PatternFill("solid", fgColor="FFF7D6")
    for r in ws.iter_rows(min_row=1, max_row=end, max_col=len(COLS)):
        for c in r:
            c.font = Font(name="Meiryo UI", size=10, bold=c.row == 2, color="FFFFFF" if c.row == 2 else "000000")
            if c.row == 2:
                c.fill = PatternFill("solid", fgColor="2F5FD0")
            elif c.row > 2:
                c.fill, c.border = yel, line
                if c.column == 5:
                    c.number_format = "#,##0.##"
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(COLS))
    ws["A1"].alignment = Alignment(wrap_text=True, vertical="top")
    ws.row_dimensions[1].height = 34
    for i, (_, k, w) in enumerate(COLS, 1):
        a = ws.cell(2, i).column_letter
        ws.column_dimensions[a].width = w
        if k in ("unit", "as_is"):
            dv = DataValidation(type="list", formula1='"円/本,円/m,円/kg"' if k == "unit" else '"○,×"', allow_blank=True)
            dv.add(f"{a}3:{a}{end}")
            ws.add_data_validation(dv)
    ws.freeze_panes = "D3"
    ws.auto_filter.ref = f"A2:{ws.cell(2, len(COLS)).column_letter}{end}"
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def _nz(x) -> str:
    return unicodedata.normalize("NFKC", str(x if x is not None else "")).strip()


def _old_sheet(wb) -> Optional[list]:
    """2026-12-25 に配った形(横に材質、縦に直径)の Excel"""
    for ws in wb.worksheets:
        rs = [list(r) for r in ws.iter_rows(values_only=True)]
        h = next((i for i, r in enumerate(rs) if r and _nz(r[0]) == "材質"), None)
        t = next((i for i, r in enumerate(rs) if r and _nz(r[0]).startswith("直径")), None)
        if h is None or t is None or t < h:
            continue
        lab, un = {_nz(r[0]): r for r in rs[h:t] if r}, {_nz(u): k for k, u in UNITS.items()}
        at = lambda k, c: (lab.get(_nz(k)) or [None] * (c + 1))[c]       # noqa: E731
        by = {}
        if "直径ごとに違う時" in wb.sheetnames:
            by = {_nz(r[0]): r for r in wb["直径ごとに違う時"].iter_rows(min_row=3, max_col=3, values_only=True) if r[0] is not None}
        out = []
        for c in range(1, len(rs[h])):
            for r in rs[t + 1:] if _nz(rs[h][c]) else []:
                if r and len(r) > c and _nz(r[0]) and _nz(r[c]):
                    o = by.get(_nz(r[0])) or (None, None, None)
                    out.append({"grade": _nz(rs[h][c]), "spec": "", "dia": r[0], "price": r[c], "unit": un.get(_nz(at("単位", c)), "m"), "bar_mm": o[1] or at("定尺全長(mm)", c), "end_mm": at("使えない端の長さ(mm)", c), "kerf_mm": at("切断しろ(mm)", c),
                                "cut_min": o[2] if o[2] is not None else at("切断(分/個)", c), "setup_min": at("段取り(分/回)", c), "as_is": _nz(at("みがき棒のまま", c)) not in ("×", "x", "X", "なし")})
        return out
    return None


def parse(data: bytes, cur: dict) -> dict:
    """Excel → 画面に出す値(保存はしない)。価格表は Excel の物に置き換え、ほかの設定は今のまま。読めない行は飛ばして bad に入れる"""
    from openpyxl import load_workbook
    from .normalize import Catalog
    try:
        wb = load_workbook(io.BytesIO(data), data_only=True)
    except Exception:  # noqa: BLE001
        raise ValueError("Excel(.xlsx)として読めません") from None
    src, un = None, {_nz(u): k for k, u in UNITS.items()}
    for ws in wb.worksheets:
        rs = list(ws.iter_rows(values_only=True))
        h = next((i for i, r in enumerate(rs) if {"材質", "直径φ"} <= {_nz(c) for c in r}), None)
        if h is None:
            continue
        at = {_nz(c): i for i, c in enumerate(rs[h]) if _nz(c)}
        src = []
        for i, r in enumerate(rs[h + 1:], h + 2):
            x = {k: r[at[_nz(n)]] if _nz(n) in at else None for n, k, _ in COLS}
            if any(_nz(x[k]) for k in ("grade", "dia", "price")):
                x.update(unit=un.get(_nz(x["unit"]), "bar"), as_is=None if not _nz(x["as_is"]) else _nz(x["as_is"]) not in ("×", "x", "X", "なし"))
                src.append((f"{i}行目", x))
        break
    if src is None:
        old = _old_sheet(wb)
        if old is None:
            raise ValueError("「材質」と「直径φ」の見出しの行が見つかりません。「Excelで書き出す」で作った形のまま入れてください")
        src = [(f"{x['grade']} φ{x['dia']}", x) for x in old]
    cat, got, bad = Catalog(), {}, []
    for name, x in src:
        try:
            i = _item(x, cat)
        except ValueError as ex:
            bad.append(f"{name}を飛ばしました({ex})")
            continue
        if item_key(i) in got:
            bad.append(f"{name}を飛ばしました(同じ材質・規格・直径の行が上にあります)")
            continue
        got[item_key(i)] = i
    a = {item_key(x): x for x in rows(cur)}
    same = lambda p, q: all((p.get(k) or None) == (q.get(k) or None) for k in ("price", "unit", "bar_mm", *EXTRA, "as_is"))       # noqa: E731
    for k, i in got.items():
        i["ref"] = bool(k in a and a[k].get("ref") and same(a[k], i))          # 値を直していない参考例だけ、参考の印を残す
    return {"value": {**DEFAULT, **cur, "items": list(got.values())}, "bad": bad, "added": len(got.keys() - a.keys()), "removed": len(a.keys() - got.keys()), "changed": sum(1 for k in a.keys() & got.keys() if not same(a[k], got[k]))}
