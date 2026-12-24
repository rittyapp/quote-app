"""下読み: AI に渡す前に、アプリが OCR で表題欄を読む(2026-12-18 ユーザー指示「100%の所は事前に終わらせて、アプリの表示に使う」)。

- 2026-12-04 の下読みテスト(_作業用一時ファイル/下読みテスト、客先Q 30枚×2組)で 図番・材質 が 100% だった読み方をそのまま使う:
  右下(表題欄)を 300dpi で切り出し → 枠線を画像から取り → ラベル(DRAWING NO / MATERIAL 等)と同じ枠の文字を値にする
- OCR: RapidOCR(PP-OCRv4 中国語・英数字に強い = テストの RapidOCR1.4。図番・材質ともに 100%)が主。
  RapidOCR 日本語(図番 93%)で図番を確かめる(2つが同じ = 一致)
- 結果は rec["preread"] に置く。header・material は書かない(AI と人の値が優先)。一覧・図面詳細は、AI がまだの間 下読みの値を出す。
  AI の後で値が違えば「下読みと違う」の印(AI の読み違いか下読みの読み違いかを人が見る)
- 品名・熱処理・表面処理も読んで残す(テストで 90〜97%。参考。画面には出さない)
"""
from __future__ import annotations

import re
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import ocr_proc
from .pdf_lock import PDF

VERSION = 1
FIELDS = {"drawing_no": r"DRAWING\s*N|^DWG\.?\s*NO|^図番|^図面番号", "part_name": r"^TITLE|^品名|^名称",
          "material": r"^MATERIAL|^材質|^材料", "heat": r"^HEAT|^熱処理", "surface": r"^SURFACE|^表面処理"}
LABEL_RE = re.compile(r"^(SIZE|SIZB|SCALE|APPD|CHK|DSGN|DRN|MATERIAL|ROUGHNESS|REFERENCE|HEAT|SURFACE|TITLE|DRAWING|SHEET|DWG|"
                      r"図番|図面番号|品名|名称|材質|材料|熱処理|表面処理|尺度|設計|製図|検図|承認)", re.I)
TESTED_LABELS = re.compile(r"DRAWING\s*N", re.I)      # テストで確かめた形式(英語の表題欄。客先Q 等)
MAT_RE = re.compile(r"(SUS\s?\d{3}[A-Z]?|A\s?\d{4}|S\d{2}C|SS\s?\d{3}|SPC[CDE]|SPH[CD]|SECC|SCM\s?\d{3}|SK[DHS]?\s?\d+|SUJ\s?\d|C\d{4}|POM|MCナイロン|SGD|STKM|FC\s?\d{3}).*", re.I)
_ENG: dict = {}


def _nl(s) -> str:
    return unicodedata.normalize("NFKC", str(s or "")).upper().strip()


def nk(s) -> str:
    s = unicodedata.normalize("NFKC", str(s or "")).upper()
    s = re.sub(r"[\s　]", "", s)
    return re.sub(r"[‐‑‒–—―−ｰ]", "-", s)


# ---------------------------------------------------------------- OCR
def _engines() -> list:
    """[(名前, 関数(img)->[(box, text, score)])]。入っている物だけ"""
    if "list" in _ENG:
        return _ENG["list"]
    out = []
    # 1) テストで図番・材質 100% だった RapidOCR 1.4(モデルが中に入っていて、ダウンロードが要らない)
    try:
        from rapidocr_onnxruntime import RapidOCR as R14
        e14 = R14()

        def g(img):
            r, _ = e14(img)
            return [(b, t, s) for b, t, s in (r or [])]
        out.append(("RapidOCR1.4", g))
    except Exception:  # noqa: BLE001
        pass
    # 2) 仕入れ見積の OCR と同じ RapidOCR 日本語(図番の確かめ用)。1) が無い時は RapidOCR 3 の既定(中国語・英数字)を主に
    try:
        from rapidocr import RapidOCR, LangRec as LR
        for nm, par in ([] if out else [("RapidOCR既定", {})]) + [("RapidOCR日本語", {"Rec.lang_type": LR.JAPAN})]:
            try:
                e = RapidOCR(params={"Global.log_level": "error", **par})

                def f(img, e=e):
                    r = e(img)
                    return list(zip(r.boxes if r.boxes is not None else [], r.txts or [], r.scores or []))
                out.append((nm, f))
            except Exception:  # noqa: BLE001
                continue
    except ImportError:
        pass
    _ENG["list"] = out
    return out


def _render(pdf: Path, dpi: int = 300):
    import numpy as np
    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf
    with PDF, pymupdf.open(pdf) as doc:
        page = doc[0]
        r = page.rect
        clip = pymupdf.Rect(r.x0 + r.width * 0.45, r.y0 + r.height * 0.62, r.x1, r.y1)   # 右下の表題欄あたり
        dpi = max(36, int(min(dpi, 6000 / (max(clip.width, clip.height) / 72))))       # 画像から作った PDF は紙がとても大きいことがある(メモリ不足になる)
        pix = page.get_pixmap(dpi=dpi, clip=clip)
        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w, pix.n)[:, :, :3][:, :, ::-1].copy()
    return img, (clip.x0, clip.y0, 72.0 / dpi)


def _boxes(raw, off):
    x0, y0, k = off
    out = []
    for b, t, s in raw:
        xs = [float(p[0]) for p in b]; ys = [float(p[1]) for p in b]
        out.append({"x0": x0 + min(xs) * k, "x1": x0 + max(xs) * k, "y0": y0 + min(ys) * k, "y1": y0 + max(ys) * k, "t": str(t).strip(), "s": float(s or 0)})
    return out


def _segments(img, off):
    """表題欄の枠線(画像から): 横線 [(y, x0, x1)]・縦線 [(x, y0, y1)](pt)"""
    import cv2
    x0p, y0p, k = off
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    bw = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)[1]
    hs, vs = [], []
    hm = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (int(25 / k), 1)))
    for c in cv2.findContours(hm, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, w, h = cv2.boundingRect(c)
        hs.append((y0p + (y + h / 2) * k, x0p + x * k, x0p + (x + w) * k))
    vm = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, int(12 / k))))
    for c in cv2.findContours(vm, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, w, h = cv2.boundingRect(c)
        vs.append((x0p + (x + w / 2) * k, y0p + y * k, y0p + (y + h) * k))
    return hs, vs


def _fields(boxes, segs) -> dict:
    """ラベルと同じ枠の中の、ラベル以外の文字を値にする(テストの fields_from と同じ)"""
    res = {}
    hs, vs = segs
    for key, pat in FIELDS.items():
        lab = next((b for b in boxes if re.search(pat, _nl(b["t"]))), None)
        if not lab:
            continue
        cx = (lab["x0"] + lab["x1"]) / 2
        bottom = min([y for y, a, b in hs if y > lab["y1"] + 0.5 and a - 1 <= cx <= b + 1] or [lab["y1"] + 30])
        top = max([y for y, a, b in hs if y < lab["y0"] + 0.5 and a - 1 <= cx <= b + 1] or [lab["y0"] - 2])
        cover = lambda a, b: a <= top + (bottom - top) * 0.3 and b >= bottom - (bottom - top) * 0.3   # noqa: E731
        right = min([x for x, a, b in vs if x > lab["x1"] and cover(a, b)] or [lab["x0"] + 300])
        left = max([x for x, a, b in vs if x < lab["x0"] + 1 and cover(a, b)] or [lab["x0"] - 4])
        vals = [b for b in boxes if b is not lab and not LABEL_RE.match(_nl(b["t"]))
                and max(top, lab["y0"] - 2) < (b["y0"] + b["y1"]) / 2 < bottom and left < (b["x0"] + b["x1"]) / 2 < right]
        vals.sort(key=lambda b: (round(b["y0"] / 6), b["x0"]))
        res[key] = {"text": " ".join(b["t"] for b in vals).strip() or "---", "score": round(min([b["s"] for b in vals] or [1.0]), 3),
                    "label": lab["t"]}
    return res


def _clean(key, v):
    if not v or v == "---":
        return v
    if key == "drawing_no":
        m = re.search(r"\d?[A-Z]{1,4}\s?\d[\d\s]{3,}\d(?:[A-Z]\d[\d\s]*\d)?(?:[-_][0-9A-Z]+)?", _nl(v))   # 4B418004P010 1 も
        return re.sub(r"\s", "", m.group(0)) if m else v
    if key == "material":
        m = MAT_RE.search(unicodedata.normalize("NFKC", v))
        return m.group(0).strip() if m else v
    return v


def read_page(pdf: Path) -> dict:
    """1ページの PDF の表題欄を下読みする"""
    t0 = time.time()
    img, off = _render(pdf)
    segs = _segments(img, off)
    per = {}
    for nm, f in _engines():
        try:
            per[nm] = _fields(_boxes(f(img), off), segs)
        except Exception as ex:  # noqa: BLE001
            per[nm] = {"_error": f"{type(ex).__name__}: {ex}"}
    names = list(per)
    if not names:
        return {"v": VERSION, "error": "OCR が入っていません(pip install rapidocr onnxruntime)", "at": datetime.now().isoformat(timespec="seconds")}
    main = per[names[0]]
    out = {"v": VERSION, "at": datetime.now().isoformat(timespec="seconds"), "sec": round(time.time() - t0, 1), "engines": names,
           "tested_format": any(TESTED_LABELS.search(_nl(x.get("label") or "")) for x in main.values() if isinstance(x, dict))}
    for key in FIELDS:
        v = _clean(key, (main.get(key) or {}).get("text"))
        if not v or v == "---" and key in ("drawing_no", "material"):
            continue
        item = {"value": v}
        others = [_clean(key, (per[n].get(key) or {}).get("text")) for n in names[1:]]
        if key == "drawing_no" and others:
            item["agree"] = any(o and nk(o) == nk(v) for o in others)
        if key == "material":
            item["ok"] = bool(MAT_RE.match(unicodedata.normalize("NFKC", v)))
        out[key] = item
    # 画面に出す確かさ: 図番・材質だけ。テストした形式(英語の表題欄)なら「下読み」、それ以外は「下読み(未確認の形式)」
    out["show"] = [k for k in ("drawing_no", "material") if k in out and (k != "material" or out[k].get("ok"))]
    return out


# ---------------------------------------------------------------- アプリの裏で回す
_SAY = {"none": False}
_LAST: dict = {}


def parts() -> list:
    """入っている OCR の部品(読み込まずに調べるだけ)"""
    from importlib.util import find_spec
    return [m for m in ("rapidocr_onnxruntime", "rapidocr") if find_spec(m)]


def state() -> dict:
    """常駐モニター用: OCR の部品があるか・最後に読んだ物"""
    return {"parts": parts(), "last": dict(_LAST) or None}


def needs(rec: dict) -> bool:
    p = rec.get("preread") or {}
    return p.get("v") != VERSION or "OCR が入っていません" in str(p.get("error") or "")   # 部品を後から入れた時は読み直す


def loop(lock) -> None:
    """【2】の図面で下読みがまだのページを、1枚ずつ下読みする。AI がまだ(TODO)のページから先に"""
    from . import store
    time.sleep(20)
    while True:
        try:
            from . import ai_order
            if not ai_order.load()["preread"]:       # 常駐モニターで「使わない」にしてある(2026-12-22)
                time.sleep(30)
                continue
            todo = []
            for p, rec in store.load_many(store.iter_json("work"), cached=True):
                if needs(rec):
                    st = (rec.get("extraction") or {}).get("status")
                    todo.append((0 if st in (None, "TODO") else 1, str(p), p))
            if not todo:
                time.sleep(60)
                continue
            if not parts():                        # 部品が無い時は図面に何も書かず、1回だけ知らせる(前は黙って飛ばしていた)
                if not _SAY["none"]:
                    _SAY["none"] = True
                    print("[!] 下読み(図番・材質の OCR)は、OCR の部品が入っていないので動いていません。サーバーPCで 自動見積もりアプリサーバー初期設定.bat を実行すると入ります")
                time.sleep(600)
                continue
            todo.sort()
            for _, _, p in todo[:20]:
                if not ai_order.load()["preread"]:
                    break
                pdf = p.with_suffix(".pdf")
                if not pdf.exists():
                    res = {"v": VERSION, "error": "ページのPDFがありません", "at": datetime.now().isoformat(timespec="seconds")}
                else:
                    try:
                        res = ocr_proc.call("preread", pdf=str(pdf))      # 別のプログラムで読む(部品が落ちても見積アプリは落ちない)
                    except ocr_proc.Crash as ex:
                        res = {"v": VERSION, "error": f"文字を読めませんでした: {ex}", "at": datetime.now().isoformat(timespec="seconds")}
                        print(f"下読みを飛ばしました(この図面はもう試しません) {p.stem}: {ex}")
                with lock:
                    try:
                        rec = store.load(p)
                    except FileNotFoundError:
                        continue
                    rec["preread"] = res
                    store.save(p, rec)
                _LAST.update(id=p.stem, at=res.get("at"), dno=(res.get("drawing_no") or {}).get("value"), mat=(res.get("material") or {}).get("value"), error=res.get("error"))
                if res.get("drawing_no"):
                    print(f"下読み {p.stem}: 図番 {res['drawing_no']['value']} 材質 {(res.get('material') or {}).get('value') or '-'} ({res.get('sec')}秒)")
            time.sleep(2)
        except ocr_proc.Off:
            time.sleep(60)                           # この PC では動かない(知らせは ocr_proc が1回だけ出す)。「OCR を直す」の後は続きから
        except Exception as ex:  # noqa: BLE001
            print(f"下読みで失敗(アプリの修正が必要): {type(ex).__name__}: {ex}")
            time.sleep(120)


def view(rec: dict) -> dict:
    """一覧・詳細に出す形: {dno, mat, agree, diff: [..], tested}。AI・人の値と違えば diff"""
    p = rec.get("preread") or {}
    if not p or p.get("error"):
        return {}
    show = set(p.get("show") or [])
    dno = (p.get("drawing_no") or {}).get("value") if "drawing_no" in show else None
    mat = (p.get("material") or {}).get("value") if "material" in show else None
    if not dno and not mat:
        return {}
    h = rec.get("header") or {}
    m = rec.get("material") or {}
    diff = []
    if dno and h.get("drawing_no") and nk(h["drawing_no"]) != nk(dno):
        diff.append(f"図番: 下読み {dno} / 今 {h['drawing_no']}")
    cur = m.get("grade_raw") or m.get("grade")
    if mat and cur:
        a, b = re.sub(r"[-\s]", "", nk(mat)), re.sub(r"[-\s]", "", nk(cur))
        if not (a.startswith(b) or b.startswith(a)):          # SUS304-HP と SUS304 は同じに見る
            diff.append(f"材質: 下読み {mat} / 今 {cur}")
    return {"dno": dno, "mat": mat, "agree": (p.get("drawing_no") or {}).get("agree"), "tested": p.get("tested_format"), "diff": diff}
