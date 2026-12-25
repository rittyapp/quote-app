"""在庫の丸棒の価格表と、旋盤の設定(2026-12-25 ユーザー指示)

材料屋(白銅・シンクス)から買わない会社のため: 直径 × 材質 の価格表を画面か Excel で入れて、材料費に使う。
- db/stock.json(会社の値。配布しない)。前の状態は db/stock_keep/ に 50 回分
- 使う棒 = 仕上がりの直径 + 取り代 以上で、価格が入っている一番細い物。空欄 = 在庫なし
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
SIZES = [round(i / 10, 1) for i in range(1, 10)] + list(range(1, 101))        # 0.1〜0.9 と 1〜100
UNITS = {"m": "円/m", "bar": "円/本", "kg": "円/kg"}
EXTRA = ("end_mm", "kerf_mm", "cut_min", "setup_min")        # 使えない端の長さ・切断しろ・切断の分(1個)・段取りの分(1回)
DEFAULT = {"lathe": False, "on": False, "since": None, "no_suppliers": False, "dia_add": 1.0, "len_add": 8.0, "cut_yen": 0, "min_yen": 0, "max_dia": None,
           "migaki": {"on": False, "ld": 5.0, "steps": False}, "sizes": SIZES, "by_size": {}, "grades": []}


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


def clean(b: dict) -> dict:
    """画面・Excel から来た値をそろえる。直せない所は ValueError"""
    from .normalize import Catalog
    cat, m = Catalog(), b.get("migaki") or {}
    n = lambda k, d, src=b: d if (x := _num(src.get(k))) is None else x           # noqa: E731
    out = {"lathe": bool(b.get("lathe")), "on": bool(b.get("on")), "since": str(b["since"])[:19] if b.get("since") else None, "no_suppliers": bool(b.get("no_suppliers")),
           "dia_add": n("dia_add", 1.0), "len_add": n("len_add", 8.0), "cut_yen": n("cut_yen", 0), "min_yen": n("min_yen", 0), "max_dia": _num(b.get("max_dia")) or None,
           "migaki": {"on": bool(m.get("on")), "ld": n("ld", 5.0, m), "steps": bool(m.get("steps"))}}
    bs = {}                                     # 直径ごとに違う時だけ: 定尺全長・切断の分
    for d, o in (b.get("by_size") or {}).items():
        v = {k: _num((o or {}).get(k), 0, 20000) for k in ("bar_mm", "cut_min")}
        if any(x is not None for x in v.values()):
            bs[key(_num(d, 0.05, 1000))] = {k: x for k, x in v.items() if x is not None}
    out["by_size"] = bs
    sizes, seen = {float(x) for x in SIZES}, set()
    out["grades"] = []
    for g in (b.get("grades") or [])[:60]:
        raw = str(g.get("grade") or "").strip()
        if not raw:
            continue
        hit = cat.grade(raw) if cat.density(raw) is None else None
        code = hit.code if hit and hit.code else raw
        if cat.density(code) is None:
            raise ValueError(f"材質「{raw}」が、アプリの材質の一覧にありません")
        if code in seen:
            raise ValueError(f"材質「{code}」が2つあります")
        seen.add(code)
        unit = g.get("unit") if g.get("unit") in UNITS else "m"
        bar = _num(g.get("bar_mm"), 1, 20000)
        pr = {}
        for d, y in (g.get("prices") or {}).items():
            try:
                dv, yv = _num(d, 0.05, 1000), _num(y)
            except ValueError as ex:
                raise ValueError(f"{code} φ{d}: {ex}") from None
            if dv and yv:
                pr[key(dv)] = yv
                sizes.add(float(dv))
        if unit == "bar" and not bar and not all((bs.get(d) or {}).get("bar_mm") for d in pr):
            raise ValueError(f"{code}: 「円/本」の時は、定尺全長(mm)を入れてください")
        out["grades"].append({"grade": code, "unit": unit, "bar_mm": bar, "max_dia": _num(g.get("max_dia")) or None, "migaki": g.get("migaki") is not False,
                              **{k: _num(g.get(k), 0, 20000) for k in EXTRA}, "prices": pr})
        if bar and (out["grades"][-1]["end_mm"] or 0) >= bar:
            raise ValueError(f"{code}: 使えない端の長さが、定尺全長より長くなっています")
    for s in b.get("sizes") or []:
        v = _num(s, 0.05, 1000)
        if v:
            sizes.add(float(v))
    out["sizes"] = [int(x) if x == int(x) else x for x in sorted(sizes)]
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
        out.append({"id": f.stem, "at": v.get("at"), "by": v.get("by"), "n": sum(len(g.get("prices") or {}) for g in v.get("grades") or [])})
    return out


def past(hid: str) -> dict:
    f = KEEP / f"{hid}.json"
    if not re.fullmatch(r"[0-9-]{10,20}", hid or "") or not f.is_file():
        raise ValueError("その控えが見つかりません")
    return json.loads(f.read_text(encoding="utf-8"))


def view() -> dict:
    from .normalize import Catalog
    from . import stock_items
    v = load()
    names = list(Catalog().materials["materials"])
    return {**DEFAULT, **v, "saved": bool(v), "flags": {k: stock_items.load()[k] for k in ("top", "calc")}, "history": history(), "names": names}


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


def _grade(s: dict, rec: dict) -> Optional[dict]:
    g = (rec.get("material") or {}).get("grade")
    return next((x for x in s.get("grades") or [] if x["grade"] == g), None)


def _limit(s: dict, g: dict) -> float:
    return min(float(x) for x in (s.get("max_dia") or 1e9, g.get("max_dia") or 1e9))


def as_is(est, rec: dict) -> bool:
    """長い軸で、みがき棒の外径をそのまま使えるか"""
    s = getattr(est, "stock", None) or {}
    m, dl = s.get("migaki") or {}, _round(rec)
    if not m.get("on") or not dl or not _applies(s, rec) or rec.get("process_main") not in ("lathe", "lathe+mill"):
        return False
    D, L = dl
    f = rec.get("features") or {}
    if L / D < float(m.get("ld") or 5) or f.get("grind_cyl_count") or rec.get("precision_class") in ("precision", "ultra") or (f.get("step_count") and not m.get("steps")):
        return False                                            # 短い・円筒研削や精密な外径・段付きは、外径を削る
    if s.get("on"):
        g = _grade(s, rec)
        return bool(g and g.get("migaki") is not False and D <= _limit(s, g) and key(D) in (g.get("prices") or {}) and f"{g['grade']}|{key(D)}" not in (s.get("empty") or ()))
    return D in [float(x) for x in est.rules["stock"]["round_std_mm"]]          # 価格表を使わない時は、規格の直径


def material(est, rec: dict, qty: int = 1) -> Optional[dict]:
    """在庫の棒で作る時の材料費(1個)と、qty 個に要る本数。在庫で作れない時は None"""
    s, dl = getattr(est, "stock", None) or {}, _round(rec)
    if not s.get("on") or not dl or not _applies(s, rec):
        return None
    g = _grade(s, rec)
    if not g:
        return None
    D, L = dl
    raw = as_is(est, rec)
    need = D if raw else D + float(s.get("dia_add") or 0)
    lim = _limit(s, g)
    d = next((x for x in sorted(float(k) for k in g.get("prices") or {}) if x >= need - 1e-6 and x <= lim and f"{g['grade']}|{key(x)}" not in (s.get("empty") or ())), None)
    if d is None:
        return None
    p, ln = float(g["prices"][key(d)]), L + float(s.get("len_add") or 0) + float(g.get("kerf_mm") or 0)
    kg = math.pi / 4 * d * d * ln / 1000 * float(est.cat.density(g["grade"]) or 0) / 1000
    o = (s.get("by_size") or {}).get(key(d)) or {}
    bar = float(o.get("bar_mm") or g.get("bar_mm") or 0)
    use = bar - float(g.get("end_mm") or 0)                      # 1本のうち使える長さ
    if bar and ln > use:
        return None                                             # 定尺に入らない長さ
    k = bar / use if bar else 1.0                               # 使えない端の分も、1個ずつに割り振る
    body = p * ln / 1000 * k if g["unit"] == "m" else p * ln / use if g["unit"] == "bar" else p * kg * k
    per = int(use // ln) if bar else None
    yen = max(body + float(s.get("cut_yen") or 0), float(s.get("min_yen") or 0))
    return {"yen": round(yen), "dia": d, "len": round(ln, 1), "kg": round(kg, 4), "price": p, "unit": UNITS[g["unit"]], "as_is": raw, "grade": g["grade"], "bar_mm": bar or None, "per_bar": per, "bars": math.ceil(qty / per) if per else None, "qty": qty, "need_mm": round(ln * qty),
            "cut_min": o.get("cut_min") if o.get("cut_min") is not None else g.get("cut_min"), "setup_min": g.get("setup_min"), "cut_yen": s.get("cut_yen") or 0,
            "label": f"在庫 φ{key(d)}" + ("(みがき棒のまま)" if raw else "")}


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
            out.append((f"φ{key(m['dia'])} {m['grade']}", float(m["setup_min"] or 0), float(m["cut_min"] or 0), n))
    return out


# ---------------------------------------------------------------- Excel
HEAD = ["材質", "単位", "定尺全長(mm)", "使えない端の長さ(mm)", "切断しろ(mm)", "切断(分/個)", "段取り(分/回)", "在庫の上限φ", "みがき棒のまま"]
KEYS = [None, "unit", "bar_mm", "end_mm", "kerf_mm", "cut_min", "setup_min", "max_dia", None]
SIDE = ["定尺全長(mm)", "切断(分/個)"]                      # 直径ごとに違う時だけ入れる列(右端)


def to_xlsx(v: dict) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.worksheet.datavalidation import DataValidation
    v = {**DEFAULT, **v}
    wb = Workbook()
    ws = wb.active
    ws.title = "材料価格表"
    ft, yel, blue = Font(name="Meiryo UI", size=10), PatternFill("solid", fgColor="FFF7D6"), PatternFill("solid", fgColor="2F5FD0")
    line = Border(bottom=Side(style="thin", color="DDDDDD"), right=Side(style="thin", color="DDDDDD"))
    gs = v["grades"] or [{"grade": "", "unit": "m", "prices": {}}]
    cols = max(len(gs) + 6, 8)
    ws.append(["黄色の所に入れてください。横に材質、縦に直径。価格が空欄の直径は「在庫なし」です。材質は右の空いている列に足せます。端数の直径は、一番下に行を足してください(順番は自由)。"])
    ws.append(["単位は 円/m・円/本・円/kg のどれか(円/本 の時は 定尺全長も)。みがき棒のまま = ○ か ×(長い軸で外径を削らずに使ってよい材質)。"])
    rows = [[h] for h in HEAD]
    for g in gs:
        for r, x in zip(rows, (g["grade"], UNITS[g["unit"]] if g["grade"] else None, *[g.get(k) for k in KEYS[2:8]], None if not g["grade"] else "×" if g.get("migaki") is False else "○")):
            r.append(x)
    for r in rows:
        ws.append(r)
    ws.append(["直径φ(mm)"])
    s2 = wb.create_sheet("直径ごとに違う時")
    s2.append(["定尺全長や切断の分が、直径によって違う時だけ入れてください(空欄 = 材料価格表の材質の値)。"])
    s2.append(["直径φ(mm)", *SIDE])
    for d in v["sizes"]:
        o = (v.get("by_size") or {}).get(key(d)) or {}
        s2.append([d, o.get("bar_mm"), o.get("cut_min")])
    for r in s2.iter_rows():
        for c in r:
            c.font = ft
            if c.row > 2 and c.column > 1:
                c.fill, c.border = yel, line
    for c in "ABC":
        s2.column_dimensions[c].width = 18
        s2[f"{c}2"].font, s2[f"{c}2"].fill = Font(name="Meiryo UI", size=10, bold=True, color="FFFFFF"), blue
    s2.freeze_panes = "B3"
    top = ws.max_row + 1
    for d in v["sizes"]:
        ws.append([d, *[(g.get("prices") or {}).get(key(d)) for g in gs]])
    for r in ws.iter_rows(min_row=1, max_row=ws.max_row, max_col=cols + 1):
        for c in r:
            c.font = ft
            if c.row >= 3 and c.column > 1 and c.row != top - 1:
                c.fill, c.border = yel, line
                if c.row >= top:
                    c.number_format = "#,##0.##"
    for r in range(3, top):
        ws.cell(r, 1).font, ws.cell(r, 1).fill = Font(name="Meiryo UI", size=10, bold=True, color="FFFFFF"), blue
    for r in (1, 2):
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=9)
        ws.cell(r, 1).alignment = Alignment(wrap_text=True, vertical="top")
        ws.row_dimensions[r].height = 34
    last = ws.cell(3, cols + 1).column_letter
    for f, r in (('"円/m,円/本,円/kg"', 4), ('"○,×"', 3 + len(HEAD) - 1)):
        dv = DataValidation(type="list", formula1=f, allow_blank=True)
        dv.add(f"B{r}:{last}{r}")
        ws.add_data_validation(dv)
    ws.column_dimensions["A"].width = 24
    for c in range(2, cols + 2):
        ws.column_dimensions[ws.cell(3, c).column_letter].width = 13
    ws.freeze_panes = ws.cell(top, 2)
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def parse(data: bytes, cur: dict) -> dict:
    """Excel → 画面に出す値(保存はしない)。価格表は Excel の物に置き換え、ほかの設定は今のまま"""
    from openpyxl import load_workbook
    try:
        wb = load_workbook(io.BytesIO(data), data_only=True)
    except Exception:  # noqa: BLE001
        raise ValueError("Excel(.xlsx)として読めません") from None
    nz = lambda x: unicodedata.normalize("NFKC", str(x if x is not None else "")).strip()       # noqa: E731
    for ws in wb.worksheets:
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        h = next((i for i, r in enumerate(rows) if r and nz(r[0]) == "材質"), None)
        t = next((i for i, r in enumerate(rows) if r and nz(r[0]).startswith("直径")), None)
        if h is not None and t is not None:
            break
    else:
        raise ValueError("「材質」と「直径φ(mm)」の行が見つかりません。「Excelで書き出す」で作った形のまま入れてください")
    lab = {nz(r[0]): r for r in rows[h:t] if r}
    at = lambda k, c: (lab.get(nz(k)) or [None] * (c + 1))[c]       # noqa: E731
    gs, sizes, bad, units = [], [], [], {nz(u): k for k, u in UNITS.items()}
    for c in range(1, len(rows[h])):
        name = nz(rows[h][c])
        if name:
            gs.append({"c": c, "grade": name, "unit": units.get(nz(at("単位", c)), "m"), **{k: at(h2, c) for k, h2 in zip(KEYS, HEAD) if k not in (None, "unit")}, "migaki": nz(at(HEAD[8], c)) not in ("×", "x", "X", "なし"), "prices": {}})
        elif any(len(r) > c and nz(r[c]) for r in rows[t + 1:]):
            bad.append(f"{c + 1}列目は価格がありますが、材質が空なので飛ばしました")
    for i, r in enumerate(rows[t + 1:], t + 2):
        if not r or not nz(r[0]):
            continue
        try:
            d = _num(r[0], 0.05, 1000)
        except ValueError:
            bad.append(f"{i}行目の直径「{r[0]}」が読めないので飛ばしました")
            continue
        sizes.append(d)
        for g in gs:
            x = r[g["c"]] if len(r) > g["c"] else None
            try:
                y = _num(x)
            except ValueError:
                bad.append(f"{g['grade']} φ{key(d)} の「{x}」が数字ではないので飛ばしました")
                continue
            if y:
                g["prices"][key(d)] = y
    by = dict(cur.get("by_size") or {})
    if "直径ごとに違う時" in wb.sheetnames:
        by = {}
        for i, r in enumerate(wb["直径ごとに違う時"].iter_rows(min_row=3, values_only=True), 3):
            r = [*r, None, None, None]
            try:
                d = _num(r[0], 0.05, 1000)
                o = {"bar_mm": _num(r[1]), "cut_min": _num(r[2])}
            except ValueError:
                bad.append(f"「直径ごとに違う時」の{i}行目が読めないので飛ばしました")
                continue
            if d and any(x is not None for x in o.values()):
                by[key(d)] = o
    new = clean({**DEFAULT, **cur, "by_size": by, "grades": [{k: v for k, v in g.items() if k != "c"} for g in gs], "sizes": sizes})
    a, b = ({(g["grade"], d): y for g in x.get("grades") or [] for d, y in (g.get("prices") or {}).items()} for x in (cur, new))
    return {"value": new, "bad": bad, "added": len(b.keys() - a.keys()), "removed": len(a.keys() - b.keys()), "changed": sum(1 for k in a.keys() & b.keys() if a[k] != b[k])}
