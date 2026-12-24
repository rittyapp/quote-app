"""仕入先ごとの『資料の読み方』(market/profiles/<仕入先>.json)で、OCR の結果を明細にする(2026-12-11 ユーザー指示)。

- 読み方ファイル: どの資料がその仕入先か(ファイル名の頭・電話・本文の会社名)、表のどこに何があるか(列の位置)、
  値の意味(4F=4面フライス 等)、材料名の言い換え、含む範囲
- 読んだ明細は検算する(員数 × 単価 = 金額、明細の合計 = 合計金額)。合わない物は「要確認」にして理由を残す
- AI は使わない(OCR の文字と位置だけ)
"""
from __future__ import annotations

import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Optional

from .paths import MARKET
from .pdf_lock import PDF

PROFILE_DIR = MARKET / "profiles"


def _n(s) -> str:
    return unicodedata.normalize("NFKC", str(s or "")).strip()


@lru_cache(maxsize=1)
def _profiles_cached(sig) -> list[dict]:
    out = []
    for p in sorted(PROFILE_DIR.glob("*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            d["_file"] = p.name
            out.append(d)
        except (OSError, ValueError):
            continue
    return out


def profiles() -> list[dict]:
    try:
        sig = tuple((p.name, p.stat().st_mtime) for p in PROFILE_DIR.glob("*.json"))
    except OSError:
        sig = ()
    return _profiles_cached(sig)


def profile_for(file_name: str = "", text: str = "") -> Optional[dict]:
    fn = _n(file_name)
    for pr in profiles():
        m = pr.get("match") or {}
        if any(fn.startswith(_n(x)) for x in m.get("file_prefix", [])):
            return pr
    t = _n(text).replace(" ", "")
    for pr in profiles():
        m = pr.get("match") or {}
        if any(_n(x).replace(" ", "") in t for x in m.get("text", [])):
            return pr
    return None


# ---------------------------------------------------------------- 数字
def _money(s: str) -> Optional[int]:
    s = _n(s).replace(" ", "")
    s = re.sub(r"(\d)\.(\d{3})(?!\d)", r"\1\2", s)        # 円にピリオドは無い: 2.986 は 2,986 の読み違い
    m = re.search(r"\d{1,3}(?:,\d{3})+|\d+", s)
    return int(m.group(0).replace(",", "")) if m else None


_SIZE = re.compile(r"(\d+(?:\.\d+)?)\s*[Xx×]\s*(\d+(?:\.\d+)?)\s*[Xx×]\s*(\d+(?:\.\d+)?)")
_JDATE = re.compile(r"(\d{2,4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")


def _ymd(m) -> Optional[str]:
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if y < 100:
        y += 2000
    if 2000 <= y <= 2100 and 1 <= mo <= 12 and 1 <= d <= 31:
        return f"{y:04d}-{mo:02d}-{d:02d}"
    return None


# ---------------------------------------------------------------- 表の読み方 "block"(シンクス型)
def _toks(ocr: dict) -> list[dict]:
    w, h = float(ocr.get("w") or 1), float(ocr.get("h") or 1)
    out = []
    for r in ocr.get("rows", []):
        out.append({**r, "t": _n(r.get("text")), "fx0": r["x0"] / w, "fx1": r["x1"] / w, "fcx": r["cx"] / w, "fcy": r["cy"] / h})
    return out


def _in(t, xr, y0, y1):
    return xr[0] <= t["fcx"] < xr[1] and y0 <= t["fcy"] < y1


def _join(ts) -> str:
    ts = sorted(ts, key=lambda t: (round(t["fcy"] * 80), t["fcx"]))
    return " ".join(t["t"] for t in ts).strip()


def _header(toks: list[dict], pr: dict) -> dict:
    head = [t for t in toks if t["fcy"] < 0.36]
    text = " ".join(t["t"] for t in sorted(head, key=lambda t: (round(t["fcy"] * 80), t["fcx"])))
    hd: dict = {}
    for k, v in (pr.get("doc_types") or {}).items():
        if k.replace(" ", "") in text.replace(" ", ""):
            hd["doc_type"] = v
    # 書類番号: 「見積No」「受注No」の右
    for lab in (pr.get("header") or {}).get("doc_no", []):
        for t in head:
            if lab in t["t"].replace(" ", ""):
                m = re.search(r"\d{5,}", t["t"])
                if not m:
                    near = [u for u in head if abs(u["fcy"] - t["fcy"]) < 0.012 and u["fcx"] > t["fcx"] and re.fullmatch(r"\d{5,}", u["t"].replace(" ", ""))]
                    m = re.search(r"\d{5,}", near[0]["t"]) if near else None
                if m:
                    hd["doc_no"] = m.group(0)
    # 日付: 右側の『26年 6月 2日』。無ければ一番上の FAX の日付
    right = [t for t in head if t["fcx"] > 0.6 and t["fcy"] > 0.05]
    for t in sorted(right, key=lambda t: t["fcy"]):
        m = _JDATE.search(t["t"])
        if m and _ymd(m):
            hd["date"] = _ymd(m); break
    if "date" not in hd:
        top = [t for t in head if t["fcy"] < 0.03]
        for t in top:
            m = _JDATE.search(t["t"])
            if m and _ymd(m):
                hd["date"] = _ymd(m); hd["date_from"] = "FAX受信日"; break
    m = re.search(r"(?<!\d)(\d{1,2})/(\d{1,2})ページ", text.replace(" ", ""))
    if m:
        hd["page_of"] = [int(m.group(1)), int(m.group(2))]
    # 合計: 「御見積合計金額」の行の金額(注文確認書は ¥ の右の大きい金額)
    for t in toks:
        if 0.25 < t["fcy"] < 0.36 and re.fullmatch(r"[¥\\]?\s*\d{1,3}(,\d{3})+|[¥\\]?\s*\d{3,}", t["t"].replace(" ", "")) and t["fcx"] > 0.6:
            hd["total"] = _money(t["t"])
    for t in head:
        if t["t"].startswith("担当"):
            hd["contact"] = t["t"].replace("担当", "").strip()
        if "ご連絡" in t["t"] or "【ご連絡】" in t["t"]:
            pass
    memo = [t for t in toks if 0.22 < t["fcy"] < 0.28 and t["fcx"] > 0.2]
    if memo:
        hd["memo"] = _join(memo)
    return hd


def parse_block(ocr: dict, pr: dict) -> tuple[dict, list[dict]]:
    toks = _toks(ocr)
    C = pr["columns"]; R = pr["rows_in_block"]
    hd = _header(toks, pr)
    # サイズの行を探す(T X W X L)。OCR が2つに割ることがあるので、同じ高さのサイズ列の文字をつなぐ
    # 寸法は必ず小数2桁(10.00)。X が抜けても、同じ高さに小数2桁の数字が3つあれば T・W・L
    cand = [t for t in toks if _in(t, C["size"], 0.36, 0.97) and re.search(r"\d+\.\d{2}", t["t"])]
    anchors = []
    for t in sorted(cand, key=lambda t: t["fcy"]):
        if anchors and abs(anchors[-1]["fcy"] - t["fcy"]) < 0.012:
            continue
        line = [u for u in toks if _in(u, C["size"], t["fcy"] - 0.008, t["fcy"] + 0.008)]
        txt = " ".join(u["t"] for u in sorted(line, key=lambda u: u["fcx"]))
        nums = re.findall(r"\d+\.\d{1,2}", txt)
        if len(nums) >= 3:
            anchors.append({"fcy": t["fcy"], "txt": txt, "dims": [float(x) for x in nums[:3]]})
        elif len(re.findall(r"\d+\.\d{2}\b", txt)) == 2 and re.search(r"[Xx×]", txt):     # 丸棒: 径 X 長さ
            anchors.append({"fcy": t["fcy"], "txt": txt, "dims": [float(x) for x in re.findall(r"\d+\.\d{2}\b", txt)], "round": True})
    items = []
    for a in anchors:
        y = a["fcy"]
        rng = lambda k: (y + R[k][0], y + R[k][1])  # noqa: E731
        name = _join([t for t in toks if _in(t, C["name"], *rng("name"))])
        no = [t for t in toks if _in(t, C["no"], y - 0.03, y + 0.03) and re.fullmatch(r"\d{1,2}", t["t"])]
        qty_t = [t for t in toks if _in(t, C["qty"], *rng("qty")) and re.fullmatch(r"\d{1,5}", t["t"].replace(",", ""))]
        price_t = [t for t in toks if _in(t, C["price"], *rng("price")) and re.search(r"\d", t["t"]) and not re.search(r"[TWL]\s*:|日", t["t"])]
        price_t.sort(key=lambda t: t["fcy"])
        nums = [_money(t["t"]) for t in price_t if _money(t["t"]) is not None]
        proc = _join([t for t in toks if _in(t, C["name"], *rng("process"))])
        note = _join([t for t in toks if _in(t, C["size"], *rng("note"))])
        order_no = _join([t for t in toks if _in(t, (0.04, 0.6), *rng("order_no")) and not re.fullmatch(r"[TWL ]+", t["t"])])
        due = _join([t for t in toks if _in(t, C["due"], *rng("due"))])
        tol = _join([t for t in toks if _in(t, C["tol"], y - 0.01, y + 0.06)])
        it = {"item_no": int(no[0]["t"]) if no else None, "name_raw": name, "dims": a["dims"],
              "size": ("φ" if a.get("round") else "") + "×".join(f"{d:g}" for d in a["dims"]), "shape": "丸棒" if a.get("round") else "板",
              "qty": int(qty_t[0]["t"].replace(",", "")) if qty_t else None,
              "unit_price": nums[0] if nums else None, "amount": nums[1] if len(nums) > 1 else None,
              "process_raw": proc, "note": note or None, "order_no": order_no or None, "due": due or None, "tolerance": tol or None}
        items.append(it)
    return hd, items


# ---------------------------------------------------------------- 値の意味をそろえる + 検算
_FACE = {"4F": "4面フライス", "6F": "6面フライス", "2F": "2面フライス"}


def _plain(s) -> str:
    """濁点を外して比べる(アルジェイド/アルジェイト/アルシェイト を同じに)"""
    s = unicodedata.normalize("NFKD", _n(s)).replace(" ", "")
    return "".join(c for c in s if not unicodedata.combining(c))


def fix_grade(s):
    """材質の記号の数字の所に混ざった英字の O・Q を 0 に(C11O0P → C1100P、SUS3O3 → SUS303)。質別の -O(焼きなまし)や ほかの英字は変えない"""
    if not s:
        return s
    t = re.sub(r"(?<![A-Za-z0-9])([ACS])(?=[0-9OoQ]{0,3}[0-9])([0-9OoQ]{4})(?![0-9])", lambda m: m[1] + re.sub("[OoQ]", "0", m[2]), str(s))
    return re.sub(r"(?<![A-Za-z0-9])(SUS\s*)(?=[0-9Oo]{0,2}[0-9])([0-9Oo]{3})(?![0-9])", lambda m: m[1] + re.sub("[Oo]", "0", m[2]), t)


def fix_size(s):
    """「C1100P-1/4H 8.00 X 15.00 X 440.00 2 0.050」のように行の文字がまるごと入ったサイズ → 8x15x440(X が抜けていても読む)。違う形はそのまま"""
    t = _n(s)
    m = re.match(r"^[A-Za-z]\S*(?:\s*\([^)]*\))?\s+(\d+\.\d{2})\s*[xX×]?\s*(\d+\.\d{2})(?:\s*[xX×]?\s*(\d+\.\d{2})(?!\d))?(?=\s|$)", t)
    return "x".join(f"{float(x):g}" for x in m.groups() if x) if m else s


def normalize(it: dict, pr: dict) -> dict:
    name = it.get("name_raw") or ""
    name = re.sub(r"^[■□●・\s]+", "", name).strip()
    name = fix_grade(name)                             # C11OOP → C1100P
    name = re.sub(r"\*\s*", "", name)
    name = re.sub(r"\b([AC])\s*([0-9O])\s*([0-9O])\s*([0-9O])\s*([0-9O])", lambda m: m.group(1) + "".join(m.groups()[1:]).replace("O", "0"), name)  # A 7 O 7 5 → A7075
    name = re.sub(r"SUS\s*([0-9O])\s*([0-9O])\s*([0-9O])\s*", lambda m: "SUS" + "".join(m.groups()).replace("O", "0"), name)  # SUS 3 O 3 → SUS303
    if re.match(r"3[01][0-9O]\s*\(", name):            # 304(C)平角棒 → SUS304(C)平角棒
        name = "SUS" + name
    name = re.sub(r"\s*注文$", "", name)
    name = re.sub(r"(?:\s+|(?<=[^\x00-\x7f]))\d{2}$", "", name)       # 左の No. が付いた時だけ外す。前は T651 → T6・HP-N01 → HP-N と、記号の数字まで消していた(2026-12-24)
    name = re.sub(r"(?<=[A-Z])\s+(?=(?:HP|P)-)|(?<=\d)\s+(?=(?:HP|P)-)", "", name)      # A7075 P-T651 → A7075P-T651
    name = re.sub(r"HP-N(?:[O0]?[1Il])?$", "HP-N01", name)              # 熱間圧延の仕上げは No.1 だけ
    grade = ""
    m = re.search(r"\(([A-Z]{1,3}\d{3,4}[A-Z0-9-]*)\)", name.replace(" ", "")) or re.match(r"((?:SUS\d{3}[A-Z]{0,2})|(?:[AC]\d{4}[A-Z0-9/-]*))", name.replace(" ", ""))
    if m:
        grade = m.group(1)
    mat = ""
    for k, v in (pr.get("material_names") or {}).items():
        if _plain(k) in _plain(name):
            mat = v.get("material", ""); grade = grade or v.get("grade", "")
            if v.get("confirm"):
                it["ask"] = v["confirm"]                   # 読み取りは正しい。意味をユーザーに確認したい事
    if not mat and grade:
        mat = "ステンレス" if grade.startswith("SUS") else {"A": "アルミ", "C": "銅合金", "S": "鋼"}.get(grade[0], "")
    pr_raw = (it.get("process_raw") or "").replace("注文", "").strip()
    face = re.search(r"(\d)\s*F", pr_raw)
    where = re.search(r"([TWL](?:\s*[TWL])+)", pr_raw.replace(" ", " "))
    proc = []
    if face:
        proc.append(_FACE.get(face.group(1) + "F", face.group(1) + "面フライス"))
    if where:
        proc.append(where.group(1).replace(" ", ""))
    # 図番になりそうな物(お客様注番)
    dno = ""
    on = it.get("order_no") or ""
    m = re.search(r"[A-Z]{1,4}\d{0,4}-[0-9A-Z]{1,8}(?:-[0-9A-Z]{1,8})*", on.upper())
    if m:
        dno = m.group(0)
    it.update(name=name, material=mat, grade=grade, process=" ".join(proc), drawing_no=dno)
    # 検算
    why = it.setdefault("check_why", [])
    q, u, a = it.get("qty"), it.get("unit_price"), it.get("amount")
    if not (q and u):
        why.insert(0, "員数か単価が読めない")
    elif a is None:
        why.insert(0, "金額が読めない(員数×単価は未確認)")
    elif q * u != a:
        if a % q == 0 and abs(a // q - u) / max(u, 1) < 0.2:   # 単価の読み違い(1文字)
            why.insert(0, f"単価を {u:,} → {a // q:,} に直した(金額÷員数)"); it["unit_price"] = a // q; it["fixed"] = True
        elif u and a % u == 0 and a // u < 10000:
            why.insert(0, f"員数を {q} → {a // u} に直した(金額÷単価)"); it["qty"] = a // u; it["fixed"] = True
        else:
            why.insert(0, f"員数×単価({q * u:,}) と 金額({a:,}) が合わない")
    it["ok"] = not [w for w in why if not w.endswith("直した(金額÷員数)") and not w.endswith("直した(金額÷単価)")]
    return it


def read_page(ocr: dict, pr: dict) -> tuple[dict, list[dict]]:
    if pr.get("layout") == "block":
        hd, items = parse_block(ocr, pr)
    else:
        return {}, []
    items = [normalize(i, pr) for i in items]
    return hd, items


# ---------------------------------------------------------------- OCR(market/ocr にキャッシュ。build_market と同じ名前・同じ設定)
OCR_DIR = MARKET / "ocr"
_ENG: dict = {}


def cache_path(file: str, page: int) -> Path:
    import hashlib
    h = hashlib.md5(f"{file}|{page}".encode("utf-8")).hexdigest()[:16]
    stem = re.sub(r"[^0-9A-Za-z_-]+", "_", Path(file).stem)[:40]
    return OCR_DIR / f"{stem}_{page}_{h}.json.gz"


def ocr_page(path: Path, page: int, name: Optional[str] = None) -> dict:
    """1ページを OCR(キャッシュがあればそれ)。name はキャッシュの名前に使う元のファイル名(移動しても同じキャッシュを使う)"""
    import gzip
    import io
    name = name or path.name
    c = cache_path(name, page)
    if c.exists():
        with gzip.open(c, "rt", encoding="utf-8") as f:
            return json.load(f)
    import fitz
    import numpy as np
    from PIL import Image
    if "eng" not in _ENG:
        from rapidocr import RapidOCR
        _ENG["eng"] = RapidOCR(params={"Global.log_level": "error", "Rec.lang_type": "japan"})
    with PDF, fitz.open(path) as doc:
        pix = doc[page - 1].get_pixmap(dpi=150)
        img = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
    out = _ENG["eng"](np.array(img))
    rows = []
    for box, txt, sc in zip(out.boxes if out.boxes is not None else [], out.txts or [], out.scores or []):
        xs = [float(p[0]) for p in box]; ys = [float(p[1]) for p in box]
        rows.append({"x0": round(min(xs)), "y0": round(min(ys)), "x1": round(max(xs)), "y1": round(max(ys)),
                     "cx": round(sum(xs) / 4), "cy": round(sum(ys) / 4), "text": str(txt), "score": round(float(sc), 3)})
    from datetime import datetime
    payload = {"file": name, "page": page, "w": img.width, "h": img.height, "rows": rows, "engine": "rapidocr-japan",
               "created_at": datetime.now().isoformat(timespec="seconds")}
    c.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(c, "wt", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    return payload
