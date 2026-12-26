"""補正値の履歴・Excel の出し入れ・一部だけの更新・件数で加減・今後の見積だけに反映・加工屋ごとの参考値(2026-12-25 ユーザー指示)

置き場: 【6】DATA/補正値/   … 履歴1つ = Excel 1つ(人が開ける・そのまま入力にも使える)。配布物には入らない(会社の値)
        【6】DATA/補正値/控え/  … 戻す時に使う正確な値(json)と 履歴.json(一覧)
値は今まで通り config/corrections.yaml(補正値)と config/process_times.yaml(加工の時間)。ここはその写しを残す・戻す
- 保存・入力・戻す・バックアップのたびに1行増える。消さない(画面から隠すだけ)。前と同じ中身の保存では増やさない
- 「保存して今後の見積もりに反映」= db/corr_eras.json に「この時刻より前に解析した図面は、履歴 X の値で計算する」と書く。図面の JSON は変えない。「全案件再計算」で消える
- Excel の空欄は「変えない」。書いてある行だけ更新する。「図面数」がある行は 今の値と件数の重みで混ぜる(5枚から出した値で大きく動かさないため)"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import re
import threading
import unicodedata
from datetime import datetime
from typing import Optional

import yaml

from .estimate import RULE_LABEL, SETUP_COUNT_DEFAULT, rule_category
from .paths import CONFIG, DATA

BOOK = DATA / "補正値"
KEEP = BOOK / "控え"
INDEX = KEEP / "履歴.json"
ERAS = DATA / "db" / "corr_eras.json"
LATHE, OWN_FIRST = CONFIG / "lathe_defaults.yaml", DATA / "db" / "corr_first.yaml"
CORR, PT, FIRST = CONFIG / "corrections.yaml", CONFIG / "process_times.yaml", CONFIG / "corrections_first.yaml"
WEIGHT = 20                       # 今の値を何枚分とみなすか(件数がまだ無い項目)
CORR_HEAD = "# 補正値(ユーザーが決める値)。アプリから保存。売価 = 原価×販売係数×global×by_customer×by_process×by_material×図面補正\n"
PROC = {"mill": "フライス", "lathe": "旋盤", "lathe+mill": "旋盤+フライス", "resin": "樹脂切削", "grind": "研削", "sheet_cut": "切断", "sheet_flat": "板金板物", "sheet_bend": "板金曲げ",
        "sheet_weld": "板金溶接", "cut_weld": "切削溶接", "assembly": "組立", "machining5": "5軸", "other": "その他"}
SC = {"default": "段取り: 読み取りに無い時の回数", "lathe_default": "段取り: 旋盤+フライスの旋盤の回数", "add": "段取り: 読み取った回数に足す", "min": "段取り: 下限(回)", "max": "段取り: 上限(回。0=なし)"}
ONE = {"margin_rate": "売価の粗利率", "margin_rate_out": "外注の粗利率", "global": "全体(加工費)"}
GRP = {"proc": ("by_process", "加工種別", "倍", 1.0), "mat": ("by_material", "材質 倍率", "倍", 1.0), "matfix": ("by_material_fixed", "材質 定額", "円/個", 0), "matmin": ("by_material_min", "材質 最低額", "円/個", 0),
       "dia": ("by_dia", "太い丸物 加工費", "倍", 1.0),                        # キーは直径(以上)。2026-12-26
       "price": ("by_price", "単価の大きさ 加工費", "倍", None),               # キーは単価(円)。1.0 も点として要る
       "cust": ("by_customer", "客先", "倍", 1.0)}
SHOP = {"shopfix": ("fixed", "加工屋 固定額", "円/個", 0), "shopk": ("k", "加工屋 加工費の倍率", "倍", 0)}
_LOCK = threading.RLock()
_mem: dict = {}
_eras: dict = {"sig": 0, "val": []}


# ───────── 今の値 ─────────
LAST_SHIPPED = "e537818378db"        # 補正値を配布物に入れていた最後の版(2026-12-25)


def prepare() -> None:
    """config/corrections.yaml はサーバーごとの値なので、配布物に入れない(2026-12-25)。無い時だけ作る:
    前から使っているサーバー = 前の版に入っていた値をそのまま引き継ぐ / 新しいサーバー = 標準値(全部 1.0・粗利率20%)"""
    with _LOCK:
        if CORR.exists():
            return
        text, how = "", "標準値"
        if (DATA / "db" / "解析済み索引.tsv").exists():
            try:
                from . import updater
                text = updater._show(LAST_SHIPPED, "config/corrections.yaml").decode("utf-8")
            except Exception:  # noqa: BLE001
                text = ""
            how = "前の版の値"
            if "margin_rate" not in text:
                text, how = "", "標準値"
                print("前の補正値を引き継げませんでした。標準値(1.0)で計算します。設定 → 補正値 の履歴か「初期値に戻す」で確かめてください")
        _write(CORR, text or CORR_HEAD + yaml.safe_dump({**first()["corr"], "updated": datetime.now().date().isoformat()}, allow_unicode=True, sort_keys=False))
        print(f"補正値のファイルを作りました({how})")


def _yaml(p) -> dict:
    try:
        d = yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else {}
    except (OSError, yaml.YAMLError):
        d = {}
    return d if isinstance(d, dict) else {}


def current() -> dict:
    return clean({"corr": _yaml(CORR), "ptimes": _yaml(PT)})


def clean(d: dict) -> dict:
    c = {k: v for k, v in (d.get("corr") or {}).items() if k != "updated" and v not in (None, "", {})}
    t = {k: v for k, v in (d.get("ptimes") or {}).items() if k != "updated" and v not in (None, "", {})}
    return {"corr": c, "ptimes": t}


def first() -> dict:
    """「初期値に戻す」の値: アプリを入れた時の補正値(配布物の中の決まった値。加工の時間は見積ルールの標準)"""
    d = _yaml(OWN_FIRST)
    return clean(d) if d.get("corr") else clean({"corr": _yaml(FIRST), "ptimes": {}})


def start_lathe() -> bool:
    """旋盤モードの初期設定から入れた時: 旋盤の補正値で始める(2026-12-26 ユーザー指示)。人が決めた値がある時は変えない"""
    with _LOCK:
        d = clean(_yaml(LATHE))
        if not d["corr"] or _index() or changes(first(), current()):
            return False
        _write(OWN_FIRST, "# このアプリの「初期値に戻す」の値(旋盤モードの初期設定から入れた時に作られる)\n" + yaml.safe_dump(d, allow_unicode=True, sort_keys=False))
        apply(d, "旋盤モードの初期値", "初期設定")
        return True


def flat(d: dict) -> dict:
    c, t, o = d.get("corr") or {}, d.get("ptimes") or {}, {}
    for k in ONE:
        if c.get(k) is not None:
            o[k] = float(c[k])
    for g, (sect, *_r) in GRP.items():
        for k, v in (c.get(sect) or {}).items():
            o[f"{g}|{k}"] = float(v)
    for name, s in (c.get("by_shop") or {}).items():
        for g, (f, *_r) in SHOP.items():
            if (s or {}).get(f) is not None:
                o[f"{g}|{name}"] = float(s[f])
    for g, sect in (("base", "base"), ("var", "variants"), ("sc", "setup_count")):
        for k, v in (t.get(sect) or {}).items():
            if v not in (None, ""):
                o[f"{g}|{k}"] = float(v)
    return o


def default(key: str):
    g, _, k = key.partition("|")
    return {"margin_rate": None, "margin_rate_out": None, "global": 1.0}.get(key) if not k else GRP[g][3] if g in GRP else SHOP[g][3] if g in SHOP else SETUP_COUNT_DEFAULT.get(k) if g == "sc" else None


def label(key: str) -> tuple:
    """(種類, 項目, 単位)"""
    g, _, k = key.partition("|")
    if key in ONE:
        return "全体", ONE[key], "倍" if key == "global" else "%"
    if g == "proc":
        return "加工種別", PROC.get(k, k), "倍"
    if g == "dia":
        return GRP[g][1], f"φ{k}以上", GRP[g][2]
    if g == "price":
        return GRP[g][1], f"{k}円", GRP[g][2]
    if g in GRP:
        return GRP[g][1], k, GRP[g][2]
    if g in SHOP:
        return SHOP[g][1], k, SHOP[g][2]
    if g == "sc":
        return "段取りの数え方", SC.get(k, k), "回"
    return ("加工の時間 基本", f"{RULE_LABEL.get(k, k)}", "分") if g == "base" else ("加工の時間 種類", k, "分")


def _check(key: str, v: float) -> None:
    g = key.partition("|")[0]
    lo, hi = (0, 0.9) if key.startswith("margin") else (0.01, 100) if key == "global" or g in ("proc", "mat", "cust", "dia", "price") else (-20, 100) if g == "sc" else (0, 10_000_000)
    if not (lo <= v <= hi):
        a, b, u = label(key)
        raise ValueError(f"{a}「{b}」の値 {v:g} は範囲の外です({'0〜90%' if key.startswith('margin') else f'{lo:g}〜{hi:g}'})")


def with_values(d: dict, vals: dict) -> dict:
    """{キー: 値} の所だけ変えた写し。None = その項目を消す(標準に戻す)"""
    d = copy.deepcopy(d)
    c, t = d.setdefault("corr", {}), d.setdefault("ptimes", {})
    for key, v in vals.items():
        g, _, k = key.partition("|")
        if v is not None:
            v = round(float(v), 4)
            _check(key, v)
            v = int(v) if v.is_integer() and g not in ("margin_rate", "margin_rate_out") else v
        if key in ONE:
            box, k = c, key
        elif g in GRP:
            box = c.setdefault(GRP[g][0], {})
            v = None if v == GRP[g][3] else v
        elif g in SHOP:
            box, k = c.setdefault("by_shop", {}).setdefault(k, {}), SHOP[g][0]
        elif g in ("base", "var", "sc"):
            box = t.setdefault({"base": "base", "var": "variants", "sc": "setup_count"}[g], {})
            v = None if g == "sc" and v == SETUP_COUNT_DEFAULT.get(k) else v
        else:
            raise ValueError(f"知らない項目です: {key}")
        box.pop(k, None) if v is None else box.__setitem__(k, v)
    if c.get("by_shop"):
        c["by_shop"] = {k: s for k, s in c["by_shop"].items() if s}
    return clean(d)


def changes(old: dict, new: dict) -> list:
    a, b, out = flat(old), flat(new), []
    for k in [*a, *[k for k in b if k not in a]]:
        x, y = a.get(k, default(k)), b.get(k, default(k))
        if x != y:
            g, n, u = label(k)
            m = 100 if u == "%" else 1
            out.append({"key": k, "group": g, "name": n, "unit": u, "old": None if x is None else round(x * m, 3), "new": None if y is None else round(y * m, 3)})
    return out


# ───────── 履歴 ─────────
def _index() -> list:
    try:
        v = json.loads(INDEX.read_text(encoding="utf-8"))
        return v if isinstance(v, list) else []
    except FileNotFoundError:
        return []
    except ValueError:                              # 書きかけなどで読めない → 控えのファイルから一覧を作り直す
        return _rebuild([])


def _rebuild(rows: list) -> list:
    have = {r["id"] for r in rows}
    for p in sorted(KEEP.glob("*.json")) if KEEP.exists() else []:
        if p.name != INDEX.name and p.stem not in have:
            try:
                rows.append({k: v for k, v in json.loads(p.read_text(encoding="utf-8")).items() if k != "data"})
            except (OSError, ValueError):
                continue
    rows.sort(key=lambda r: r.get("id") or "")
    return rows


def _write(p, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(p)


def _add(kind: str, by: str, data: dict, name: str = "", mode: str = "", ch: Optional[list] = None) -> dict:
    rows = _index()
    t = datetime.now()
    hid = t.strftime("%Y%m%d_%H%M%S")
    while any(r["id"] == hid for r in rows):
        hid += "a"
    safe = re.sub(r"[^0-9A-Za-zぁ-んァ-ヶ一-龠ー_-]", "", unicodedata.normalize("NFKC", name))[:30]
    e = {"id": hid, "at": t.isoformat(timespec="seconds"), "kind": kind, "by": by, "name": name, "mode": mode, "file": f"補正値_{hid}_{safe or kind}.xlsx",
         "n": len(ch or []), "what": [f"{c['name']} {_s(c['old'])}→{_s(c['new'])}" for c in (ch or [])[:6]]}
    _write(KEEP / f"{hid}.json", json.dumps({**e, "data": data}, ensure_ascii=False, indent=1))
    try:
        (BOOK / e["file"]).write_bytes(to_xlsx(data))
    except Exception as ex:  # noqa: BLE001  Excel が作れなくても、戻すための控え(json)は残っている
        print(f"補正値の履歴の Excel を作れませんでした(控えは残っています): {ex}")
    _write(INDEX, json.dumps([*rows, e], ensure_ascii=False, indent=1))
    return e


def _s(v) -> str:
    return "なし" if v is None else f"{v:g}"


def data_of(hid: str) -> dict:
    if not re.fullmatch(r"[0-9]{8}_[0-9]{6}a*", str(hid or "")):
        raise ValueError("その履歴がありません")
    if hid not in _mem:
        try:
            _mem[hid] = clean(json.loads((KEEP / f"{hid}.json").read_text(encoding="utf-8"))["data"])
        except (OSError, ValueError, KeyError):
            raise ValueError("その履歴の控えが読めません(「取得」を押すと、フォルダの中身から一覧を作り直します)") from None
    return copy.deepcopy(_mem[hid])


def note(kind: str, by: str, name: str = "", mode: str = "", force: bool = False) -> Optional[dict]:
    """今の値を履歴に残す。前の履歴と同じ中身なら増やさない(force = バックアップ)"""
    with _LOCK:
        now, rows = current(), _index()
        last = None
        if rows:
            try:
                last = data_of(rows[-1]["id"])
            except ValueError:
                pass
        ch = changes(last, now) if last is not None else []
        if last is not None and not ch and not force:
            return None
        return _add(kind, by, now, name, mode, ch)


def ensure() -> None:
    """変える前に呼ぶ: まだ履歴に無い状態(最初の値・ファイルを直接直した値)を残しておく"""
    note("最初の値" if not _index() else "設定ファイルの変更", "アプリ")


def apply(data: dict, kind: str, by: str, name: str = "", mode: str = "all") -> dict:
    """補正値を入れ替える。前の状態は必ず先に履歴に残す"""
    with _LOCK:
        ensure()
        old, new = current(), clean(data)
        prev = _index()[-1]["id"]
        for k, v in flat(new).items():
            _check(k, v)
        today = datetime.now().date().isoformat()
        _write(CORR, CORR_HEAD + yaml.safe_dump({**new["corr"], "updated": today}, allow_unicode=True, sort_keys=False))
        if new["ptimes"] != old["ptimes"]:
            _write(PT, "# 加工工程の時間(ユーザーが決める値)。設定 → 補正値 →「加工工程の時間」から保存。\n" + yaml.safe_dump({**new["ptimes"], "updated": today}, allow_unicode=True, sort_keys=False))
        ch = changes(old, new)
        if mode == "future" and ch:
            _write(ERAS, json.dumps([*eras(), {"until": datetime.now().isoformat(timespec="seconds"), "id": prev}], ensure_ascii=False, indent=1))
        elif mode == "all" and eras():
            _write(ERAS, "[]")
        e = note(kind, by, name, mode)
        print(f"補正値を変えました({kind}・{'全案件' if mode == 'all' else '今後の見積だけ'}・{len(ch)}か所) ← {by}")
        return {"ok": True, "changes": ch, "entry": e}


def rows() -> dict:
    with _LOCK:
        ix = _index()
        cur, now = None, current()
        for r in reversed(ix):
            try:
                if not changes(data_of(r["id"]), now):
                    cur = r["id"]
                    break
            except ValueError:
                continue
        return {"rows": ix[::-1], "now": cur, "folder": str(BOOK), "eras": eras(), "weight": WEIGHT}


def hide(ids: list, on: bool) -> dict:
    with _LOCK:
        ix = _index()
        for r in ix:
            if r["id"] in set(ids):
                r["hidden"] = bool(on)
        _write(INDEX, json.dumps(ix, ensure_ascii=False, indent=1))
    return {"ok": True}


def take(by: str) -> dict:
    """「取得」: 隠した履歴を全部表示に戻す。フォルダに人が置いた Excel も一覧に入れる(補正値は変えない)"""
    with _LOCK:
        ix = _rebuild(_index())
        n = sum(1 for r in ix if r.pop("hidden", None))
        _write(INDEX, json.dumps(ix, ensure_ascii=False, indent=1))
        known, add, bad = {r.get("file") for r in ix} | {r.get("from_file") for r in ix}, 0, []
        for p in sorted(BOOK.glob("*.xlsx")) if BOOK.exists() else []:
            if p.name in known or p.name.startswith("~$"):
                continue
            try:
                r = parse(p.read_bytes(), weight=False)
                e = _add("フォルダから取得", by, r["data"], p.stem[:40], "", r["changes"])
                ix = _index()
                ix[-1]["from_file"] = p.name
                _write(INDEX, json.dumps(ix, ensure_ascii=False, indent=1))
                add += bool(e)
            except Exception as ex:  # noqa: BLE001
                bad.append(f"{p.name}({ex})")
    return {"ok": True, "shown": n, "added": add, "bad": bad}


# ───────── Excel ─────────
HEAD = ["種類", "項目", "値", "単位", "図面数", "今までの図面数", "標準", "メモ", "キー(消さない)"]


def _code(name: str) -> str:
    """会社名を出さない時の書き方: 取引先番号。番号の無い会社は、名前から作る決まった符号"""
    try:
        from . import buy_quotes as bq
        c = str((bq._entry_for(name) or {}).get("code") or "").strip()
    except Exception:  # noqa: BLE001
        c = ""
    return f"No.{c}" if c else "会社-" + hashlib.sha1(name.encode("utf-8")).hexdigest()[:6]


def _is_company(key: str) -> bool:
    return key.partition("|")[0] in ("cust", *SHOP)


def to_xlsx(data: dict, names: bool = True, est=None, grades=(), variants=(), notes: Optional[dict] = None) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    f, f0, cnt = flat(data), flat(first()), (data.get("corr") or {}).get("counts") or {}
    T = (getattr(est, "rules", None) or {}).get("time") or {}
    base = {k: v for s in ("per_lot", "per_part") for k, v in (T.get(s) or {}).items() if isinstance(v, (int, float)) and not k.endswith(("_ratio", "_ratio_max"))}
    keys1 = [*ONE, *[f"proc|{p}" for p in PROC]]
    for g in list(sorted({k.partition("|")[2] for k in f if k.startswith("mat")} | set(grades))):
        keys1 += [f"mat|{g}", f"matfix|{g}", f"matmin|{g}"]
    keys1 += [f"dia|{k}" for k in sorted({k[4:] for k in f if k.startswith("dia|")} | ({"24", "40"} if not any(k.startswith("dia|") for k in f) else set()), key=float)]
    keys1 += [f"price|{k}" for k in sorted({k[6:] for k in f if k.startswith("price|")} or {"1500", "3000"}, key=float)]
    keys1 += [k for k in f if k.startswith("cust|")]
    for s in dict.fromkeys(k.partition("|")[2] for k in f if k.startswith("shop")):
        keys1 += [f"shopfix|{s}", f"shopk|{s}"]
    keys2 = [f"sc|{k}" for k in SC] + [f"base|{k}" for k in sorted({*base, *[k[5:] for k in f if k.startswith("base|")]}, key=lambda k: (rule_category(k), k))]
    keys2 += [f"var|{k}" for k in dict.fromkeys([*[k[4:] for k in f if k.startswith("var|")], *variants])]
    from openpyxl.formatting.rule import FormulaRule
    wb = Workbook()
    ft, hf, yel, gray = Font(name="Meiryo UI", size=10), Font(name="Meiryo UI", size=10, bold=True, color="FFFFFF"), PatternFill("solid", fgColor="FFF7D6"), Font(name="Meiryo UI", size=9, color="888888")
    org = PatternFill("solid", fgColor="F8B26A")
    line = Border(bottom=Side(style="thin", color="DDDDDD"))

    def sheet(ws, title, keys):
        ws.title = title
        ws.append([f"{title}: 黄色の「値」を書き換えて、設定 → 補正値 →「Excelで入力」。空欄の行は変えません(標準に戻す時は「標準」の値を書く)"])
        ws.append(["「図面数」= その値を何枚の図面から出したか。書くと、今の値と枚数の重みで混ぜます(少ない枚数で大きく動かさないため)。空欄なら書いた値がそのまま入ります"])
        ws.append(["オレンジ色の「値」= 標準と違う値(書き換えると色も変わります)"])
        ws.append(HEAD)
        for k in keys:
            g, n, u = label(k)
            v = f.get(k)
            std = base.get(k[5:]) if k.startswith("base|") else f0.get(k, default(k))
            nm, kk = n, k
            if _is_company(k) and not names:
                nm = _code(n)
                kk = k.partition("|")[0] + "|" + nm
            m = 100 if u == "%" else 1
            ws.append([g, nm, None if v is None else round(v * m, 4), u, None, cnt.get(k), None if std is None else round(std * m, 4), (notes or {}).get(k, ""), kk])
        for r in ws.iter_rows():
            for c in r:
                c.font = ft
        ws.cell(3, 1).fill = org
        for r in (1, 2, 3):
            ws.cell(r, 1).alignment = Alignment(wrap_text=True, vertical="top")
            ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=8)
            ws.row_dimensions[r].height = 32 if r < 3 else 20
        for c in ws[4]:
            c.font, c.fill = hf, PatternFill("solid", fgColor="2F5FD0")
        for r in ws.iter_rows(min_row=5):
            for c in r:
                c.border = line
            r[2].fill = r[4].fill = yel
            r[8].font = gray
        for col, w in zip("ABCDEFGHI", (22, 44, 12, 8, 10, 14, 10, 40, 30)):
            ws.column_dimensions[col].width = w
        ws.freeze_panes = "C5"
        ws.auto_filter.ref = f"A4:I{ws.max_row}"
        ws.conditional_formatting.add(f"C5:C{max(ws.max_row, 5)}", FormulaRule(formula=['AND($C5<>"",$C5<>$G5)'], fill=PatternFill("solid", bgColor="F8B26A"), font=Font(bold=True)))
    sheet(wb.active, "補正値", keys1)
    sheet(wb.create_sheet(), "加工の時間", keys2)
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def _key_from(kind: str, item: str, key: str, cur: dict, shops: dict) -> Optional[str]:
    """行 → キー。キーの欄が無い(人が足した)行は、種類と項目の名前から"""
    kind, item, key = (unicodedata.normalize("NFKC", str(x or "")).strip() for x in (kind, item, key))
    g, _, k = key.partition("|")
    if key in ONE or (k and (g in GRP or g in SHOP or g in ("base", "var", "sc"))):
        if _is_company(key) and re.match(r"No\.|会社-", k):
            nm = shops.get(k)
            return f"{g}|{nm}" if nm else None
        return key
    for kk in (*ONE, *[f"proc|{p}" for p in PROC], *[f"sc|{x}" for x in SC], *[f"base|{x}" for x in RULE_LABEL]):
        a, b, _u = label(kk)
        if kind == unicodedata.normalize("NFKC", a) and item in (unicodedata.normalize("NFKC", b), kk.partition("|")[2]):
            return kk
    for g, t in {**{g: v[1] for g, v in GRP.items() if g != "proc"}, **{g: v[1] for g, v in SHOP.items()}, "var": "加工の時間 種類"}.items():
        if kind == unicodedata.normalize("NFKC", t) and item:
            if g in ("dia", "price"):                    # 「φ24以上」「24」「1,500円」
                m = re.search(r"\d+(?:\.\d+)?", item.replace(",", ""))
                return f"{g}|{float(m[0]):g}" if m else None
            nm = shops.get(item, item) if g in ("cust", *SHOP) else item
            return None if re.match(r"No\.|会社-", nm) and g in ("cust", *SHOP) else f"{g}|{nm}"
    return None


def parse(blob: bytes, weight: bool = True, k0: float = WEIGHT, base: Optional[dict] = None) -> dict:
    """Excel → 今の値に重ねた物。{"data", "changes", "rows"(書いてあった行数), "bad"(読めなかった行)}。保存はしない"""
    from openpyxl import load_workbook
    cur = base or current()
    f, vals, bad, n_rows = flat(cur), {}, [], 0
    counts = dict((cur.get("corr") or {}).get("counts") or {})
    names = {k.partition("|")[2] for k in f if _is_company(k)}
    try:
        from . import buy_quotes as bq, customers
        names |= {v.get("name") for v in bq._scope_edits().values() if v.get("name")}
        names |= {c.get("name") for c in (_yaml(customers.FILE).get("customers") or []) if c.get("name")}
    except Exception:  # noqa: BLE001
        pass
    shops = {_code(n): n for n in names} if names else {}
    try:
        wb = load_workbook(io.BytesIO(blob), data_only=True)
    except Exception:  # noqa: BLE001
        raise ValueError("Excel(.xlsx)として開けませんでした。「Excelで書き出す」で作った形の物を入れてください") from None
    mix = {}
    for ws in wb.worksheets:
        col = None
        for i, r in enumerate(ws.iter_rows(values_only=True), 1):
            cells = [str(x or "").strip() for x in r]
            if col is None:
                if "項目" in cells and "値" in cells:
                    col = {h: cells.index(h) for h in ("種類", "項目", "値", "図面数", "標準", "キー(消さない)") if h in cells}
                continue
            g = lambda h: r[col[h]] if h in col and col[h] < len(r) else None   # noqa: E731
            v = g("値")
            if v in (None, ""):
                continue
            n_rows += 1
            at = f"「{ws.title}」{i}行目 {g('項目') or ''}"
            key = _key_from(g("種類"), g("項目"), g("キー(消さない)"), f, shops)
            try:
                x = float(str(v).replace(",", "").replace("%", "").replace("円", "").strip())
                n = g("図面数")
                n = float(n) if n not in (None, "") else None
            except ValueError:
                bad.append(f"{at}: 数字ではありません({v})")
                continue
            if not key:
                bad.append(f"{at}: どの補正値か分かりません(種類と項目の名前を確かめてください)")
                continue
            if label(key)[2] == "%":
                x = x / 100 if not (isinstance(v, float) and 0 < v < 1 and "%" not in str(v)) else x     # 0.2 と書いても 20% と読む
            now = f.get(key, default(key))
            if now is None and not n and isinstance(g("標準"), (int, float)) and round(float(str(v).replace("%", "")), 4) == round(float(g("標準")), 4):
                continue                            # 今も標準のままの項目に標準の値が書いてある → 変わらない
            if now is None and n and isinstance(g("標準"), (int, float)):
                now = g("標準") / (100 if label(key)[2] == "%" else 1)      # 標準の値から、枚数の重みで動かす
            if n and n > 0:
                if weight and now is not None and not (key.startswith("shop") and key not in f) and x != now:
                    w = float(counts.get(key) or k0)
                    mix[key] = {"n": n, "w": w, "raw": x}
                    x = (now * w + x * n) / (w + n)
                    if key.startswith("sc|"):
                        x = round(x)
                counts[key] = int(float(counts.get(key) or 0) + n)
            try:
                _check(key, x)
            except ValueError as ex:
                bad.append(f"{at}: {ex}")
                continue
            if now is None or round(x, 4) != round(now, 4):
                vals[key] = x
    if not n_rows and not bad:
        raise ValueError("値が書いてある行がありません(「種類・項目・値」の見出しがある表を入れてください)")
    new = with_values(cur, vals)
    if counts:
        new["corr"]["counts"] = counts
    ch = changes(cur, new)
    for c in ch:
        if c["key"] in mix:
            m, q = mix[c["key"]], 100 if c["unit"] == "%" else 1
            c.update(n=m["n"], weight=m["w"], raw=round(m["raw"] * q, 3))
    return {"data": new, "changes": ch, "rows": n_rows, "bad": bad}


# ───────── 試算・今後の見積だけ ─────────
def using(est, data: dict):
    e = copy.copy(est)
    e.corr, e.ptimes, e._fixed_corr = copy.deepcopy(data.get("corr") or {}), copy.deepcopy(data.get("ptimes") or {}), True
    return e


def trial(est, data: dict, recs) -> dict:
    """保存する前の試算: 何枚の値段が変わるか・平均で何%動くか・原価割れの増減。保存はしない"""
    from . import price_lock
    e, n, ch, lock, loss0, loss1, ds, big = using(est, data), 0, 0, 0, 0, 0, [], []
    for rec in recs:
        o = rec.get("estimate") or {}
        if (rec.get("extraction") or {}).get("status") == "TODO" or o.get("unit_price") is None or o.get("status") == "SKIP":
            continue
        n += 1
        if price_lock.frozen(rec):
            lock += 1
            continue
        try:
            x = e.estimate(rec)
        except Exception:  # noqa: BLE001
            continue
        a, b = o.get("unit_price"), x.get("unit_price")
        loss0, loss1 = loss0 + bool(o.get("below_cost")), loss1 + bool(x.get("below_cost"))
        if a and b is not None and a != b:
            ch += 1
            ds.append(b / a - 1)
            big.append((abs(b / a - 1), {"no": (rec.get("header") or {}).get("drawing_no") or rec.get("id"), "old": a, "new": b}))
    big.sort(key=lambda x: -x[0])
    return {"drawings": n, "changed": ch, "locked": lock, "avg": round(sum(ds) / len(ds) * 100, 1) if ds else 0, "loss_before": loss0, "loss_after": loss1, "big": [b for _, b in big[:5]]}


def eras() -> list:
    try:
        sig = ERAS.stat().st_mtime_ns
    except OSError:
        return []
    if _eras["sig"] != sig:
        try:
            v = json.loads(ERAS.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            v = []
        _eras.update(sig=sig, val=v if isinstance(v, list) else [])
    return list(_eras["val"])


def era_id(rec: dict) -> Optional[str]:
    """「今後の見積もりに反映」より前に解析した図面が使う補正値の履歴。無ければ None(今の値)"""
    es = eras()
    if not es:
        return None
    x = rec.get("extraction") or {}
    t = str(x.get("at") or "")[:19]
    if x.get("reanalyze") or rec.get("reanalyze_history") or not t:       # 解析し直した図面は、取り込んだ時刻で見る
        t = str((rec.get("provenance") or {}).get("input_at") or t)[:19]
    return next((e["id"] for e in es if t and t < e["until"]), None)


def estimator(est, rec: dict):
    if getattr(est, "_fixed_corr", False):
        return est
    hid = era_id(rec)
    if not hid:
        return est
    try:
        return using(est, data_of(hid))
    except ValueError as ex:
        print(f"前の補正値の控えが読めないので、今の補正値で計算します: {ex}")
        return est


# ───────── 加工屋ごとの参考値 ─────────
def shop_quotes(corr: dict, e: dict) -> list:
    """固定額 + 1個あたりの加工費 × 倍率(材料・段取り込み、メッキなどの処理は別)。参考の値段で、見積には入れない(人が「外注費に使う」を押した時だけ入る)"""
    part = (e.get("machining") or {}).get("part_yen")
    if part is None:
        return []
    return [{"name": n, "yen": int(round((s.get("fixed") or 0) + (s.get("k") or 0) * part, -1)), "fixed": s.get("fixed") or 0, "k": s.get("k") or 0, "part": part}
            for n, s in (corr.get("by_shop") or {}).items() if s and s.get("k")]
