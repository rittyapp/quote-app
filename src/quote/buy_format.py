"""仕入先ごとの見積書のフォーマット(2026-12-26 ユーザー指示)

「この会社の、この位置の文字は、この項目」を覚えて、OCR の文字を項目に分ける。材質の欄が無い会社の資料で、ほかの文字が材質に入るのを防ぐ。
- db/buy_formats.json(配布しない)。1つの会社に何種類でも保存できる。読む時は、同じ会社の中で一番よく読めた物を使う
- 列の位置は紙の幅に対する割合。FAX のずれは、見出しの文字(品名・単価 など)の位置で合わせ直す
- 下書きはアプリが作る(罫線・見出し・人が直した値から)。解析AIに頼むのは「どの位置が何か」だけで、金額は伏せた文字を渡す
- 読み直し(再取得)は AI を使わない。人が入れた欄は、頼まれた時だけ入れ替える"""
from __future__ import annotations

import json
import re
import threading
import unicodedata
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import buy_quotes as bq

FILE = bq.DB / "buy_formats.json"
WORK = bq.DB / "buy_format_work"
FIELDS = {"drawing_no": "図番", "name": "品名", "grade": "材質", "size": "サイズ", "qty": "数量", "unit_price": "単価", "amount": "金額", "process": "処理・加工", "note": "備考", "item_no": "行の No.", "": "使わない"}
MULTI = {"one": "1行", "top": "2行以上(単価は一番上の行)", "bottom": "2行以上(単価は一番下の行)"}
END = ["合計", "小計", "総計", "摘要", "消費税", "以下余白"]
_LOCK = threading.RLock()
_WORDS = [("unit_price", r"単価|@"), ("amount", r"金額|価格"), ("qty", r"数量|員数|個数"), ("drawing_no", r"図番|図面|品番|部番|部品番号|型番"), ("grade", r"材質|材料"), ("size", r"寸法|サイズ|形状"),
          ("process", r"処理|加工|仕様"), ("name", r"品名|名称|件名|品目|内容"), ("spec", r"規格"), ("note", r"備考|摘要"), ("item_no", r"^(N[oO0]\.?|番号|項|項目|行)$"), ("", r"単位|納期"),
          ("unit_price", r"価$|^単$"), ("amount", r"額$|^金$"), ("qty", r"^数|量$"), ("name", r"^品|名$"), ("", r"^位$|^単位")]
_NUM = re.compile(r"^[¥\\￥]?\d{1,3}(?:[,.]\d{3})+(?:\.\d{1,2})?[-円]?$|^[¥\\￥]?\d+(?:\.\d{1,2})?[-円]?$")
_DNO = re.compile(r"^(?=.*\d)(?=.*[-A-Za-z])[0-9A-Za-z][0-9A-Za-z\-_/.()]{5,}$")
_SZ = re.compile(r"^[φΦø]?\d+(?:\.\d+)?[φΦø]?[xX×*]?$|^[xX×*]$|^[φΦø]?\d+(?:\.\d+)?[φΦø]?(?:[xX×*]\d+(?:\.\d+)?)+[xX×*LlHh]?$")


def _n(s) -> str:
    return unicodedata.normalize("NFKC", str(s if s is not None else "")).strip()


def _c(s) -> str:
    return re.sub(r"\s+", "", _n(s))


def num(s) -> Optional[float]:
    t = _c(s).strip("¥\\-円")
    if not _NUM.match(t):
        return None
    t = re.sub(r"\.(\d{3})(?!\d)", r"\1", t).replace(",", "")          # 円にピリオドの区切りは無い: 2.986 = 2,986 の読み違い
    x = float(t)
    return int(x) if x == int(x) else x


def size(s) -> str:
    """「6.0x 20x 392」→ 6x20x392、「6.0φ x 511」→ φ6x511。寸法の形ではない物はそのまま"""
    t = re.sub(r"[×X*]", "x", _c(s)).replace("Φ", "φ").replace("ø", "φ").strip("x")
    ps = t.split("x")
    out = []
    for p in ps:
        m = re.match(r"^(φ?)(\d+(?:\.\d+)?)(φ?)([LlHhtT]?)$", p)
        if not m:
            return re.sub(r"\s+", " ", _n(s))
        out.append(("φ" if m[1] or m[3] else "") + f"{float(m[2]):g}")
    return "x".join(out)


# ---------------------------------------------------------------- 保存
def all_() -> list:
    try:
        return json.loads(FILE.read_text(encoding="utf-8")).get("formats") or []
    except (OSError, ValueError):
        return []


def of(supplier) -> list:
    k = bq.nk(supplier)
    return [f for f in all_() if k and bq.nk(f.get("supplier")) == k] if k else []


def _write(fs: list) -> None:
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"formats": fs}, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(FILE)


def clean(f: dict) -> dict:
    cols = []
    for c in f.get("columns") or []:
        try:
            a, b = round(float(c["x0"]), 4), round(float(c["x1"]), 4)
        except (KeyError, TypeError, ValueError):
            raise ValueError("列の位置が数字ではありません") from None
        if not (0 <= a < b <= 1):
            raise ValueError("列の位置は、左から右へ 0〜1 の割合にしてください")
        fd = str(c.get("field") or "")
        if fd not in FIELDS:
            raise ValueError(f"項目「{fd}」は使えません")
        cols.append({"field": fd, "x0": a, "x1": b})
    cols.sort(key=lambda c: c["x0"])
    for a, b in zip(cols, cols[1:]):
        if b["x0"] < a["x1"]:
            b["x0"] = a["x1"]
    if not any(c["field"] in ("unit_price", "amount") for c in cols):
        raise ValueError("「単価」か「金額」の列を1つ決めてください")
    return {"id": str(f.get("id") or ""), "supplier": str(f.get("supplier") or "").strip(), "name": str(f.get("name") or "").strip()[:40], "columns": [c for c in cols if c["x1"] - c["x0"] > 0.003],
            "anchors": [{"t": _c(a["t"])[:20], "x": round(float(a["x"]), 4)} for a in (f.get("anchors") or [])[:30] if _c(a.get("t"))], "y0": round(float(f.get("y0") or 0.3), 4), "y1": round(float(f.get("y1") or 0.95), 4),
            "end": [_c(x)[:20] for x in f.get("end") or END if _c(x)][:12], "multi": f.get("multi") if f.get("multi") in MULTI else "one", "grade_note": bool(f.get("grade_note")), "round2": bool(f.get("round2")),
            "fix": [[_n(a)[:30], _n(b)[:30]] for a, b in (x for x in f.get("fix") or [] if len(x) == 2) if _n(a) and _n(a) != _n(b)][:60], "src": f.get("src") or None}


def save(f: dict, by: str = "") -> dict:
    v = clean(f)
    if not v["supplier"]:
        raise ValueError("仕入先を決めてください")
    with _LOCK:
        fs = all_()
        now = datetime.now()
        v["id"] = v["id"] or f"f{now:%y%m%d%H%M%S%f}"[:17]
        if not v["name"]:
            v["name"] = f"フォーマット{sum(bq.nk(x['supplier']) == bq.nk(v['supplier']) for x in fs if x['id'] != v['id']) + 1}"
        v.update(at=now.isoformat(timespec="seconds"), by=by)
        i = next((i for i, x in enumerate(fs) if x["id"] == v["id"]), None)
        if i is None:
            fs.append(v)
        else:
            fs[i] = v
        _write(fs)
    return v


def delete(fid: str) -> None:
    with _LOCK:
        _write([f for f in all_() if f["id"] != fid])


# ---------------------------------------------------------------- 読む
def turn(ocr: dict) -> dict:
    """上下が逆さに届いた FAX か(見出しの行より上に金額が並ぶ)。ocr["rot"] に 0 か 180 を入れる。逆さの時は位置を反対に読む(文字は正しく読めている)"""
    if "rot" not in ocr:
        ocr["rot"] = 0
        ts = toks(ocr)
        hd = _head_guess(ts)
        if hd:
            y = sum(t["y"] for t in hd) / len(hd)
            up, dn = (sum(1 for t in ts if (t["y"] < y - 0.01) == u and abs(t["y"] - y) > 0.01 and num(t["t"]) is not None) for u in (True, False))
            if y > 0.45 and up > dn and any(t["y"] > y and re.search(r"見\s*積|TEL|FAX|御中|住所", t["t"]) for t in ts):
                ocr["rot"] = 180
    return ocr


def toks(ocr: dict) -> list:
    if ocr.get("rot") == 180:
        return [{**t, "x0": 1 - t["x1"], "x1": 1 - t["x0"], "x": 1 - t["x"], "y": 1 - t["y"]} for t in toks({**ocr, "rot": 0})]
    w, h = float(ocr.get("w") or 1), float(ocr.get("h") or 1)
    return [{"t": _n(r["text"]), "x0": r["x0"] / w, "x1": r["x1"] / w, "x": r["cx"] / w, "y": r["cy"] / h} for r in ocr.get("rows") or [] if _n(r.get("text"))]


def _lines(ts: list, tol: float = 0.007) -> list:
    out: list = []
    for t in sorted(ts, key=lambda t: t["y"]):
        if out and abs(out[-1][0]["y"] - t["y"]) < tol:
            out[-1].append(t)
        else:
            out.append([t])
    return [sorted(x, key=lambda t: t["x"]) for x in out]


def _find_head(ts: list, anchors: list):
    """見出しの行と、FAX のずれ (a, b): 今の位置 = a × 覚えた位置 + b"""
    want = {}
    for a in anchors:
        want.setdefault(a["t"], []).append(a["x"])
    best = (0, None, [])
    for ln in _lines(ts):
        ps = []
        for t in ln:
            xs = want.get(_c(t["t"]))
            if xs:
                x = min(xs, key=lambda x: abs(x - t["x"]))
                if abs(x - t["x"]) < 0.06:
                    ps.append((x, t["x"]))
        if len(ps) > best[0]:
            best = (len(ps), ln, ps)
    n, ln, ps = best
    if n < 2:
        return None, 1.0, 0.0
    mx, my = sum(p[0] for p in ps) / n, sum(p[1] for p in ps) / n
    sxx = sum((p[0] - mx) ** 2 for p in ps)
    a = sum((p[0] - mx) * (p[1] - my) for p in ps) / sxx if n >= 3 and sxx > 0.02 else 1.0
    a = a if 0.95 < a < 1.05 else 1.0
    return sum(t["y"] for t in ln) / len(ln), a, my - a * mx


def _split(t: dict, cuts: list) -> list:
    """1つの文字の固まりが列の境目をまたぐ時、境目に近い空白・縦線・全角と半角の変わり目で分ける。cuts = [(位置, 行の No. の右か)]"""
    for c, no in cuts:
        if t["x0"] + 0.008 < c < t["x1"] - 0.008:
            s, w = t["t"], t["x1"] - t["x0"]
            ws = [1 if ord(ch) < 0x2000 else 2 for ch in s]          # 全角は半角の2倍の幅
            pos = [sum(ws[:i]) / sum(ws) for i in range(len(s) + 1)]
            at = (c - t["x0"]) / w
            near = lambda i, d: abs(pos[i] - at) <= d and s[:i].strip() and s[i:].strip()       # noqa: E731
            cand = [m.end() for m in re.finditer(r"[\s|｜]+", s) if near(m.end(), max(0.2, 2 / len(s)))] or [i for i in range(1, len(s)) if not no and ws[i] != ws[i - 1] and near(i, 0.12)]
            if not cand and not no and min(c - t["x0"], t["x1"] - c) > 0.03:                    # 切れ目が無い: 幅の割合で分ける
                cand = [min(range(1, len(s)), key=lambda i: abs(pos[i] - at))] if len(s) > 3 else []
            if cand:
                i = min(cand, key=lambda i: abs(pos[i] - at))
                m = t["x0"] + w * pos[i]
                return [{**t, "t": s[:i].strip("|｜ "), "x1": m, "x": (t["x0"] + m) / 2}] + _split({**t, "t": s[i:].strip(), "x0": m, "x": (m + t["x1"]) / 2}, cuts)
    return [t]


def _table(ocr: dict, f: dict) -> dict:
    """{"rows": [[列ごとの文字の固まり]], "cols": 今の紙での列, "y0", "y1", "head": 見出しが見つかったか, "ts"}"""
    ts = toks(ocr)
    hy, a, b = _find_head(ts, f.get("anchors") or [])
    cols = [{**c, "x0": a * c["x0"] + b, "x1": a * c["x1"] + b} for c in f["columns"]]
    y0 = (hy + 0.006) if hy is not None else f["y0"]
    y1 = min([t["y"] for t in ts if t["y"] > y0 + 0.012 and any(_c(t["t"]).startswith(e) for e in f["end"])] or [f["y1"] if hy is None or f["y1"] > y0 else 0.97]) - 0.004
    body = [u for t in ts if y0 < t["y"] < y1 for u in _split(t, [(q["x0"], p["field"] == "item_no") for p, q in zip(cols, cols[1:])])]
    at = lambda t: next((i for i, c in enumerate(cols) if c["x0"] <= t["x"] < c["x1"]), None)       # noqa: E731
    keys = [i for i, c in enumerate(cols) if c["field"] == "unit_price"] or [i for i, c in enumerate(cols) if c["field"] == "amount"]
    ys: list = []
    for t in sorted((t for t in body if at(t) in keys and num(t["t"]) is not None), key=lambda t: t["y"]):
        if not ys or t["y"] - ys[-1] > 0.008:
            ys.append(t["y"])
    gap = sorted(b - a for a, b in zip(ys, ys[1:]))
    gap = gap[len(gap) // 2] if gap else 0.025
    rows = [[[] for _ in cols] for _ in ys]
    for t in body:
        i = at(t)
        if i is None or not ys:
            continue
        if f["multi"] == "top":
            r = max((k for k, y in enumerate(ys) if y <= t["y"] + 0.008), default=None)
            ok = r is not None and t["y"] - ys[r] < max(gap, 0.05)
        elif f["multi"] == "bottom":
            r = min((k for k, y in enumerate(ys) if y >= t["y"] - 0.008), default=None)
            ok = r is not None and ys[r] - t["y"] < max(gap, 0.05)
        else:
            r = min(range(len(ys)), key=lambda k: abs(ys[k] - t["y"]))
            ok = abs(ys[r] - t["y"]) < min(gap * 0.6, 0.02)
        if ok:
            rows[r][i].append(t)
    return {"rows": rows, "cols": cols, "y0": y0, "y1": y1, "head": hy is not None, "ts": ts, "ys": ys}


def _strip_no(T: dict) -> None:
    """行の No. が、次の列の文字の頭にくっついて読まれた物を外す(「3 27-15」を「327-15」と読む)。No. の列へはみ出している時だけ"""
    k = next((i for i, c in enumerate(T["cols"]) if c["field"] == "item_no"), None)
    if k is None or k + 1 >= len(T["cols"]):
        return
    got = [(r, int(m[0])) for r, row in enumerate(T["rows"]) for t in row[k] if (m := re.fullmatch(r"\d{1,3}", _c(t["t"])))]
    base = max({n - r for r, n in got}, key=[n - r for r, n in got].count) if got else 1
    edge = T["cols"][k]["x1"]
    for r, row in enumerate(T["rows"]):
        for t in row[k + 1][:]:
            m = re.match(rf"^{base + r}\s*[|｜]?\s*(?=\S{{3}})", t["t"])
            if m and not row[k] and t["x0"] < edge - (0.008 if t["t"][m.end()].isdigit() else 0.002):
                t["t"] = t["t"][m.end():]


def _join(ts: list) -> str:
    return re.sub(r"\s+", " ", " ".join(t["t"].strip("|｜ ") for ln in _lines(ts) for t in ln)).strip()


def read(ocr: dict, f: dict) -> dict:
    """{"rows": [行], "ok": 検算が合った行の数, "head": 見出しが見つかったか}"""
    T = _table(turn(ocr), f)
    _strip_no(T)
    out = []
    for row, y in zip(T["rows"], T["ys"]):
        v: dict = {}
        for c, ts in zip(T["cols"], row):
            s = _join(ts)
            if c["field"] and s:
                v[c["field"]] = f"{v[c['field']]} {s}" if c["field"] in v else s
        q, u, a = num(re.sub(r"[^\d,.]+$", "", _c(v.get("qty")))), num(v.get("unit_price")), num(v.get("amount"))
        why = []
        if q is None and u and a is not None and a % u == 0 and 0 < a // u < 100000:
            q = int(a // u)
            why.append("数量は、金額 ÷ 単価 から出した")
        if u is None and a is not None and q:
            u = a / q if a % q else a // q
            why.append("単価は、金額 ÷ 数量 から出した")
        r = {k: v.get(k) or None for k in ("drawing_no", "name", "grade", "process", "note")}
        if r["drawing_no"]:
            r["drawing_no"] = re.sub(r"\s+", "", r["drawing_no"]) if _DNO.match(_c(r["drawing_no"])) else r["drawing_no"]
        for x, z in f.get("fix") or []:
            r.update({k: r[k].replace(x, z) for k in ("name", "grade", "process", "note") if r[k]})
        sz = size(v["size"]) if v.get("size") else None
        if sz and f.get("round2") and re.fullmatch(r"[\d.]+x[\d.]+", sz):
            sz = "φ" + sz
        no = re.sub(r"\D", "", v.get("item_no") or "")
        out.append({**r, "size": sz, "qty": q, "unit_price": u, "amount": a, "item_no": int(no) if no and len(no) < 4 else None, "why": why, "y": round(y, 4)})
    tot = None
    am = next((c for c in T["cols"] if c["field"] == "amount"), None)
    if am:
        tot = next((n for t in sorted(T["ts"], key=lambda t: t["y"]) if t["y"] >= T["y1"] - 0.002 and am["x0"] - 0.01 <= t["x"] < am["x1"] + 0.01 and (n := num(t["t"]))), None)
    full = bool(tot) and bool(out) and all(r["qty"] and r["unit_price"] for r in out) and abs(sum(r["qty"] * r["unit_price"] for r in out) - tot) < 1
    for r in out:
        q, u, a = r["qty"], r["unit_price"], r["amount"]
        good = bool(q and u) and (a is None or abs(q * u - a) < 1 or full)
        if full and q and u:
            r["amount"] = q * u
        if not good:
            r["why"].append("数量か単価が読めない" if not (q and u) else f"数量×単価({q * u:,g})と、資料の金額({a:,g})が合わない")
        r["ok"] = good
    if f.get("grade_note"):
        g = next((m[1] for t in T["ts"] if (m := re.search(r"材\s*質\s*[:：]\s*(\S.*)", t["t"]))), None)
        for r in out:
            r["grade"] = r["grade"] or g
    return {"rows": out, "ok": sum(r["ok"] for r in out), "head": T["head"], "total": tot, "cols": [[round(c["x0"], 4), round(c["x1"], 4)] for c in T["cols"]], "y0": round(T["y0"], 4), "y1": round(T["y1"], 4)}


def pick(ocr: dict, supplier):
    """この会社のフォーマットの中で、一番よく読めた物。(フォーマット, 結果)。使える物が無ければ (None, None)"""
    best = (None, None, (-1,))
    for f in of(supplier):
        r = read(ocr, f)
        n = sum(1 for x in r["rows"] if x["unit_price"])
        sc = (r["ok"], r["head"], n)
        if n and (r["head"] or r["ok"]) and sc > best[2]:
            best = (f, r, sc)
    return best[0], best[1]


def here(ocr: dict, f: dict) -> dict:
    """保存してあるフォーマットを、この紙での位置に直した物(画面で重ねて見せる・直すため)"""
    r, d = read(ocr, f), draft(ocr)
    cols = [{**c, "x0": min(max(a, 0), 1), "x1": min(max(b, 0), 1)} for c, (a, b) in zip(f["columns"], r["cols"])]
    return {**f, "columns": cols, **({"anchors": d["anchors"], "y0": r["y0"], "y1": r["y1"]} if r["head"] and d["anchors"] else {})}


def to_rows(f: dict, r: dict, page: int) -> list:
    """読んだ結果 → 見積の行。空の欄は空のまま入れる(推定で埋めない)"""
    return [{**{k: x.get(k) for k in ("drawing_no", "name", "grade", "size", "process", "note", "qty", "unit_price", "amount", "item_no")}, "page": page, "check": {"ok": x["ok"], "why": x["why"]}, "ocr": True, "fmt": f["id"], "rv": bq.RV, "guess": None, "unread": None, "seq": i}
            for i, x in enumerate(r["rows"], 1) if x["unit_price"]]


# ---------------------------------------------------------------- 1ページを見る(OCR と罫線)
def look(rel: str, page: int) -> dict:
    """OCR のプログラムの中で動く。文字と、縦の罫線の位置"""
    import io

    import numpy as np
    from PIL import Image

    from . import read_profiles as rp
    from .pdf_lock import PDF, opened
    ocr = rp.ocr_page(bq.BUY / rel, page, rel)
    with opened(bq.BUY / rel) as doc, PDF:
        img = np.array(Image.open(io.BytesIO(doc[page - 1].get_pixmap(dpi=150).tobytes("png"))).convert("L"))
    turn(ocr)
    return {**ocr, "v": vlines(img[::-1, ::-1] if ocr["rot"] else img, toks(ocr))}


def vlines(img, ts: list) -> list:
    """見出しの行から下へ続く縦の罫線の位置(割合)"""
    import numpy as np
    hd = _head_guess(ts)
    if not hd:
        return []
    h, w = img.shape
    y = sum(t["y"] for t in hd) / len(hd)
    d = img[int(h * max(0, y - 0.004)):int(h * min(1, y + 0.10))] < 150
    if not d.size:
        return []
    e = d.copy()
    for s in (1, 2):                                     # 傾きの分、左右2点まで同じ線とみなす
        e[:, s:] |= d[:, :-s]
        e[:, :-s] |= d[:, s:]
    on = np.flatnonzero(e.mean(axis=0) > 0.85)
    out: list = []
    for x in on:
        if out and x - out[-1][1] <= 4:
            out[-1][1] = x
        else:
            out.append([x, x])
    return [round(float(a + b) / 2 / w, 4) for a, b in out]


_LOOK: dict = {}


def page(rel: str, p: int) -> dict:
    k = (rel, p)
    if k not in _LOOK:
        from . import ocr_proc
        v = ocr_proc.call("look", timeout=600, rel=rel, page=p)
        while len(_LOOK) > 40:
            _LOOK.pop(next(iter(_LOOK)))
        _LOOK[k] = v
    return _LOOK[k]


# ---------------------------------------------------------------- 下書き(AI を使わない)
def _word(s: str) -> Optional[str]:
    s = _c(s)
    return next((f for f, p in _WORDS if re.search(p, s)), None)


def _head_guess(ts: list) -> list:
    """単価・数量・金額などが並ぶ行"""
    best: tuple = (0, [])
    for ln in _lines(ts, 0.009):
        if len(ln) < 3:
            continue
        tx = "".join(_c(t["t"]) for t in ln)
        n = sum(bool(re.search(p, tx)) for p in (r"単価|価", r"金額|額", r"数量|員数|個数", r"品.?名|名称|品番|図番|図面", r"規格|材質|寸法|サイズ", r"備考|摘要|単位"))
        if len(tx) <= 60 and n > best[0]:
            best = (n, ln)
    return best[1] if best[0] >= 3 else []


def _kind(ss: list) -> str:
    """同じ列に並ぶ文字から、図番・サイズ・それ以外を見分ける"""
    n = len(ss) or 1
    if sum(bool(_DNO.match(_c(s))) and not _SZ.match(_c(s)) for s in ss) / n > 0.6:
        return "drawing_no"
    if sum(bool(_SZ.match(_c(s))) for s in ss) / n > 0.6:
        return "size"
    return "name"


def draft(ocr: dict, taught: Optional[list] = None) -> dict:
    """罫線・見出し・文字の並びから作る下書き。taught = 人が直した行 [{"unit_price","qty","fields": {...}}]"""
    ts, v = toks(turn(ocr)), list(ocr.get("v") or [])
    hd = _head_guess(ts)
    if not hd:
        return {"columns": [], "anchors": [], "y0": 0.3, "y1": 0.95, "end": END, "multi": "one", "grade_note": False, "round2": False, "fix": [], "note": "表の見出し(単価・数量 など)を見つけられませんでした。右の「列を足す」で決めるか、解析AIに頼んでください"}
    hy = sum(t["y"] for t in hd) / len(hd)
    y1 = min([t["y"] for t in ts if t["y"] > hy + 0.02 and any(_c(t["t"]).startswith(e) for e in END)] or [0.96])
    if len(v) < 4:                                       # 罫線が無い表: 見出しの文字の間で分ける
        labs: list = []
        for t in hd:
            if labs and len(_c(labs[-1]["t"])) == 1 and len(_c(t["t"])) == 1 and _word(labs[-1]["t"] + t["t"]):
                labs[-1] = {**labs[-1], "t": labs[-1]["t"] + t["t"], "x1": t["x1"]}
            else:
                labs.append(dict(t))
        v = [max(0.0, labs[0]["x0"] - 0.03)] + [round((a["x1"] + b["x0"]) / 2, 4) for a, b in zip(labs, labs[1:])] + [min(1.0, labs[-1]["x1"] + 0.04)]
    cells = [(a, b) for a, b in zip(v, v[1:]) if b - a > 0.012]
    body = [t for t in ts if hy + 0.008 < t["y"] < y1 - 0.004]
    cols, seen = [], set()
    for a, b in cells:
        lab = "".join(_c(t["t"]) for t in hd if a <= t["x"] < b)
        fd = _word(lab) if lab else None
        subs = [(a, b, fd)]
        if fd in ("name", "drawing_no", "size", "spec"):
            iv: list = []                                # 1つの欄の中に、図番と寸法が並んでいる時は、すき間で分ける
            for t in sorted((t for t in body if a <= t["x"] < b), key=lambda t: t["x0"]):
                if iv and t["x0"] < iv[-1][1] + 0.012:
                    iv[-1][1] = max(iv[-1][1], t["x1"])
                    iv[-1][2].append(t["t"])
                else:
                    iv.append([t["x0"], t["x1"], [t["t"]]])
            ks: list = []
            for x0, x1, ss in iv:
                k = _kind(ss)
                if ks and ks[-1][2] == k:
                    ks[-1][1] = x1
                else:
                    ks.append([x0, x1, k])
            if len(ks) > 1:
                cut = [a] + [round((p[1] + q[0]) / 2, 4) for p, q in zip(ks, ks[1:])] + [b]
                subs = [(cut[i], cut[i + 1], ks[i][2]) for i in range(len(ks))]
            elif ks and fd == "name" and ks[0][2] != "name":
                subs = [(a, b, ks[0][2])]
            elif ks and fd == "spec" and ks[0][2] == "size":
                subs = [(a, b, "size")]
        cols += [{"x0": x, "x1": y, "field": f} for x, y, f in subs]
    names = {c["field"] for c in cols}
    if not names & {"name", "drawing_no", "spec"}:       # 品名・図番の見出しが読めない時: 文字が入っている一番広い列
        w = max((c for c in cols if not c["field"] and any(c["x0"] <= t["x"] < c["x1"] for t in body)), key=lambda c: c["x1"] - c["x0"], default=None)
        if w:
            w["field"] = _kind([t["t"] for t in body if w["x0"] <= t["x"] < w["x1"]])
            names.add(w["field"])
    for c in cols:
        if c["field"] == "spec":
            c["field"] = "name" if "name" not in names else "note"
            names.add("name")
        c["field"] = c["field"] or ""
        if c["field"] and c["field"] in seen and c["field"] != "size":
            c["field"] = ""
        seen.add(c["field"])
    f = {"columns": cols, "anchors": [{"t": _c(t["t"]), "x": round(t["x"], 4)} for t in hd], "y0": round(hy + 0.006, 4), "y1": round(y1, 4), "end": END, "multi": "one", "grade_note": False, "round2": False, "fix": [], "note": ""}
    return teach(ocr, f, taught or [])


def teach(ocr: dict, f: dict, taught: list) -> dict:
    """人が直した値と同じ文字がある列を、その項目にする。人が空にした項目は、列から外す"""
    if not taught or not f["columns"]:
        return f
    cf = {**f, "columns": [{**c} for c in f["columns"]]}
    T = _table(ocr, cf)
    _strip_no(T)
    ui, qi = (next((i for i, c in enumerate(cf["columns"]) if c["field"] == k), None) for k in ("unit_price", "qty"))
    vote: dict = {}
    for t in taught:
        for row in T["rows"]:
            if ui is None or num(_join(row[ui])) != num(t.get("unit_price")) or (qi is not None and num(_join(row[qi])) != num(t.get("qty"))):
                continue
            for k, val in (t.get("fields") or {}).items():
                if k not in ("drawing_no", "name", "grade", "size"):
                    continue
                if not _c(val):
                    vote[(k, None)] = vote.get((k, None), 0) + 1
                for i, ts in enumerate(row):
                    s = _join(ts)
                    if _c(val) and s and (_c(s) == _c(val) or (k == "size" and size(s) == size(val))):
                        vote[(k, i)] = vote.get((k, i), 0) + 1
    cols = cf["columns"]
    for (k, i), _ in sorted(vote.items(), key=lambda x: x[1]):          # 多く合った物を最後に(優先)
        for j, c in enumerate(cols):
            if c["field"] == k and j != i:
                c["field"] = ""
        if i is not None:
            cols[i]["field"] = k
    if vote:
        cf["note"] = "直してある行を見本にしました"
    return cf


# ---------------------------------------------------------------- 解析AI に覚えさせる
_AI: dict = {}                                           # 資料|ページ → {"state": run/ok/ng, "message", "fmt", "at"}


def _mask(s: str) -> str:
    """金額は伏せて渡す(形だけ残す)"""
    t = _c(s)
    return re.sub(r"\d", "9", s) if _NUM.match(t) and re.search(r"[,¥\\￥]|\.\d\d$|\d{5,}", t) else s


def ai_state(rel: str, p: int) -> dict:
    return dict(_AI.get(f"{rel}|{p}") or {})


def ask_ai(rel: str, p: int, supplier: str, taught: list, cur: Optional[dict] = None, attempt: int = 1, why: str = "") -> dict:
    from . import agent_runner
    ocr, key = page(rel, p), f"{rel}|{p}"
    d = WORK / (re.sub(r"[^0-9A-Za-z_-]", "_", Path(rel).stem)[:40] + f"_{p}")
    d.mkdir(parents=True, exist_ok=True)
    out = d / "結果.json"
    try:
        out.unlink()
    except OSError:
        pass
    base = cur if cur and cur.get("columns") else draft(ocr, taught)
    ts = [t for t in toks(ocr) if t["y"] > 0.18]
    txt = ("# 見積書の列の割り振り\n\nFAX の見積書を OCR した文字の一覧から、「どの横の位置が、どの項目か」を決めてください。金額は 9 に伏せてあります。\n\n## 出す物\n"
           f"`{out.relative_to(bq.DB.parents[1]).as_posix()}` に、次の形の JSON だけを書く(ほかのファイルは変えない・作らない。書いたら終わる)\n```json\n"
           + json.dumps({"columns": [{"field": "drawing_no", "x0": 0.07, "x1": 0.25}, {"field": "unit_price", "x0": 0.63, "x1": 0.73}], "multi": "one", "end": ["合計", "摘要"], "note": "迷った所を短く"}, ensure_ascii=False) + "\n```\n"
           "- x0, x1 は紙の幅を 1 とした左端・右端。列は左から右へ、重ならないように、表の左端から右端まで切れ目なく並べる\n"
           f"- field は {', '.join(f'{k or chr(39) * 2}({v})' for k, v in FIELDS.items())} だけ\n"
           "- 1つの欄に2つの項目が並んでいる時(品名の欄に図番と寸法など)は、すき間で列を分ける\n"
           "- 材質の欄が無い資料では grade を使わない。別の文字を材質に入れない。サイズの数字が何か所かに分かれている時は、1つの size の列にまとめる\n"
           f"- multi は one({MULTI['one']}) / top({MULTI['top']}) / bottom({MULTI['bottom']})。1件が紙の何行を使うか\n- end は、表の終わりの下にある言葉\n"
           + ("\n## 人が直した見本(この位置の文字を、この項目に入れたい。最優先)\n" + "".join(f"- {json.dumps({FIELDS.get(k, k): v if _c(v) else '(空にする)' for k, v in (t.get('fields') or {}).items() if k in FIELDS}, ensure_ascii=False)}\n" for t in taught[:12]) if taught else "")
           + "\n## アプリが作った下書き(直してよい)\n```json\n" + json.dumps({"columns": base["columns"], "multi": base["multi"]}, ensure_ascii=False) + "\n```\n"
           + (f"\n## 前の答えの直す所\n{why}\n" if why else "")
           + f"\n## 縦の罫線の位置\n{ocr.get('v') or 'なし'}\n\n## 文字(左端 右端 高さ | 文字)\n" + "".join(f"{t['x0']:.3f} {t['x1']:.3f} {t['y']:.3f} | {_mask(t['t'])}\n" for ln in _lines(ts) for t in ln))
    (d / "依頼.md").write_text(txt, encoding="utf-8")
    now = datetime.now().isoformat(timespec="seconds")

    def done(rc, log, stopped):
        try:
            a = json.loads(out.read_text(encoding="utf-8-sig"))
            f = clean({**base, "columns": a.get("columns"), "multi": a.get("multi"), "end": sorted({*(a.get("end") or []), *END})})
        except OSError:
            _AI[key] = {"state": "ng", "at": now, "message": "解析AIから答えが返りませんでした" + (f"({stopped})" if stopped else "(トークン切れの時は、枠が戻ってからもう一度)") + "。アプリの下書きは、そのまま使えます"}
            return
        except (ValueError, TypeError, AttributeError) as ex:
            f, a = None, {}
            bad = f"JSON の形が違う: {ex}"
        if f:
            r = read(ocr, f)
            bad = "" if r["rows"] and r["ok"] == len(r["rows"]) else ("この割り振りでは1行も読めない" if not r["rows"] else f"{len(r['rows'])}行のうち{len(r['rows']) - r['ok']}行で、数量×単価=金額 にならない")
        if bad and attempt < 2 and not stopped:
            ask_ai(rel, p, supplier, taught, cur, attempt + 1, bad)
            return
        _AI[key] = {"state": "ok" if f else "ng", "at": now, "fmt": f, "message": ("解析AIの割り振りを入れました。" + (f"確認してください({bad})" if bad else "数量×単価=金額 も合っています") + (f"。AIのメモ: {str(a.get('note'))[:100]}" if a.get("note") else "")) if f else "解析AIの答えを使えませんでした。アプリの下書きは、そのまま使えます"}
    _AI[key] = {"state": "run", "at": now, "message": f"解析AIがフォーマットを見ています({attempt}回目)"}
    r = agent_runner.run_task(f"buyfmt:{d.name}", f"【6】DATA/{(d / '依頼.md').relative_to(bq.DB.parent).as_posix()} の依頼だけを実行してください(フォルダ名は先頭の【6】も含めます)。終わったら作業をやめてください。", done, 15)
    if not r.get("started"):
        _AI[key] = {"state": "run" if r.get("running") else "ng", "at": now, "message": r.get("message") or "解析AIを始められませんでした"}
    return ai_state(rel, p)


# ---------------------------------------------------------------- 再取得
RUN: dict = {"total": 0, "done": 0, "now": None, "rows": 0, "kept": 0, "none": [], "bad": 0, "at": None, "on": False}
_Q: deque = deque()


def reread(files: list, human: bool, by: str, recalc) -> dict:
    """選んだ資料を、保存してあるフォーマットで読み直す(裏で1件ずつ)"""
    with _LOCK:
        if not RUN["on"]:
            RUN.update(total=0, done=0, rows=0, kept=0, none=[], bad=0)
        wait = {q[0] for q in _Q}
        new = [f for f in dict.fromkeys(files) if f and f not in wait and str(f).lower().endswith(".pdf")]
        _Q.extend((f, human, by) for f in new)
        RUN["total"] += len(new)
        go = bool(new) and not RUN["on"]
        if go:
            RUN["on"] = True
    if go:
        threading.Thread(target=_work, args=(recalc,), daemon=True).start()
    return state()


def state() -> dict:
    with _LOCK:
        return {**RUN, "none": RUN["none"][:20], "none_n": len(RUN["none"])}


def _work(recalc) -> None:
    while True:
        with _LOCK:
            if not _Q:
                RUN.update(on=False, now=None, at=datetime.now().isoformat(timespec="seconds"))
                print(f"仕入先FAX: 再取得が終わりました。資料 {RUN['done']} 件・明細 {RUN['rows']} 行" + (f"・フォーマットに合わない資料 {len(RUN['none'])} 件(前の値のまま)" if RUN["none"] else ""))
                return
            f, human, by = _Q.popleft()
            RUN["now"] = f
        try:
            one(f, human, by, recalc)
        except Exception as ex:  # noqa: BLE001
            RUN["none"].append({"file": f, "why": str(ex)[:120]})
            print(f"仕入先FAX: 再取得で読めない資料があります(資料を開いて確認。前の値はそのまま): {f}: {type(ex).__name__}: {ex}")
        RUN["done"] += 1


def one(rel: str, human: bool, by: str, recalc) -> int:
    from .pdf_lock import opened
    old = [r for r in bq.all_quotes() if r.get("file") == rel and r.get("origin") != "market"]
    sup = next((r["supplier"] for r in old if r.get("supplier")), None) or next((r.get("supplier") for r in bq.view()["rows"] if r.get("file") == rel and r.get("supplier")), None)
    if not of(sup):
        RUN["none"].append({"file": rel, "why": f"「{sup or '仕入先不明'}」のフォーマットがありません"})
        return 0
    with opened(bq.BUY / rel) as doc:
        n = len(doc)
    new, miss = [], []
    for p in range(1, n + 1):
        f, r = pick(page(rel, p), sup)
        if f:
            new += to_rows(f, r, p)
        else:
            miss.append(p)
    if not new:
        RUN["none"].append({"file": rel, "why": "保存してあるフォーマットでは読めません"})
        return 0
    if human:
        old = [{**r, "human_fields": [k for k in r.get("human_fields") or [] if k in ("supplier", "date")]} for r in old]
    keep = [r for r in old if (r.get("page") or 1) in miss]                # 合わなかったページは触らない
    base = [r for r in old if r not in keep and not str(r["id"]).startswith("dq:")]
    if base:
        from .buy5_batch import _merge
        rows = _merge(base, new)
        hf = {r["id"]: r.get("human_fields") or [] for r in base}
        for r in rows:
            if human and "unit_price" in r:
                r["human_fields"] = hf.get(r["id"], [])
            if r["id"] not in hf:                          # 前は取りこぼしていた行
                r.update({k: base[0].get(k) for k in ("supplier", "supplier_raw", "date", "file", "sha", "scope") if base[0].get(k) is not None})
            RUN["kept"] += len([k for k in hf.get(r["id"], []) if k in ("drawing_no", "name", "grade", "size", "qty", "unit_price")])
    else:
        sha = bq.file_sha((bq.BUY / rel).read_bytes())
        d = bq.from_filename(Path(rel).name).get("date")
        rows = [{**x, "id": f"b5:{sha[:12]}:{x['page']}:{i}", "origin": "buy5", "bulk": True, "src_name": Path(rel).name, "supplier": sup, "date": d, "file": rel, "sha": sha} for i, x in enumerate(new, 1)]
    saved = bq.add_rows(rows, f"再取得({by})" if by else "再取得")
    RUN["rows"] += len(new)
    RUN["bad"] += sum(not x["check"]["ok"] for x in new)
    hit = [r for r in saved if r.get("drawing_no")]
    if hit:
        recalc(bq.pages_for(hit))
    return len(new)
