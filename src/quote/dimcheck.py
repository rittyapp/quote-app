"""外形寸法の照合: 図面に書いてある数字(PDFの文字 → 無ければ OCR)に、読み取った外形寸法があるかを確かめる(2026-12-22 ユーザー指示)。

- 1番に PDF の文字を使う(CAD から出した PDF。ほぼ正確・一瞬)。文字が無い図面だけ、図面全体を OCR で読む(横書きと、90度回した縦書きの2回)
- 数字は rec["dimcheck"] = {"v", "src": "text"/"ocr", "nums": [...], "at"} に置く。寸法・材料・見積は変えない(印を付けるだけ)
- 照合は画面に出す時に今の寸法でする。人が寸法を直したら、すぐ結果も変わる(OCR のやり直しは要らない)
- 解析の邪魔をしない: 解析が終わった図面だけを、裏で1枚ずつ。CPU は2つまで、読んだ時間と同じだけ休む。解析AIは待たせない
- 2026-12-22 実物36枚で確認: 文字の無い図面19枚の外形寸法は、OCR で全部見つかった"""
from __future__ import annotations

import re
import time
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from . import ocr_proc
from .pdf_lock import PDF

VERSION = 1
MIN_TEXT = 50            # これより文字が多ければ PDF の文字を使う
MIN_NUMS = 5             # 読めた数字がこれより少ない図面は、照合の結果を出さない(読めていないだけなので)
NUM = re.compile(r"(?<![\d.])\d{1,5}(?:\.\d{1,4})?(?![\d])")
_ENG: dict = {}


def numbers(texts) -> list:
    """文字の並び → 図面の数字。「φ20」「4-M5」「R3」「1,200」「20.」も"""
    out = set()
    for t in texts:
        t = unicodedata.normalize("NFKC", str(t))
        t = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", t)                     # 1,200 → 1200
        t = re.sub(r"(?<=\d)[,、・](?=\d)", ".", t)                        # OCR が小数点を , と読む
        t = re.sub(r"(?<=\d)[Oo](?=[\d.]|\b)", "0", t)
        for m in NUM.findall(t):
            v = float(m)
            if v > 0:
                out.add(v)
            if re.fullmatch(r"0\d+(?:\.\d+)?", m):                        # φ20 を 020 と読む
                out.add(float(m[1:]))
    return sorted(out)


def _engine():
    if "f" not in _ENG:
        f = None
        try:
            from rapidocr import RapidOCR
            e = RapidOCR(params={"Global.log_level": "error", "EngineConfig.onnxruntime.intra_op_num_threads": 2, "EngineConfig.onnxruntime.inter_op_num_threads": 1})

            def f(img, det=True):
                r = e(img, use_det=det, use_cls=False, use_rec=True)
                return [t for t, s in zip(r.txts or [], r.scores or []) if s >= 0.5]
        except Exception:  # noqa: BLE001
            try:
                from rapidocr_onnxruntime import RapidOCR as R14
                e14 = R14(intra_op_num_threads=2, inter_op_num_threads=1)

                def f(img, det=True):
                    r, _ = e14(img, use_det=det, use_cls=False)
                    return [x[-2] for x in (r or []) if float(x[-1]) >= 0.5]
            except Exception:  # noqa: BLE001
                f = None
        _ENG["f"] = f
    return _ENG["f"]


def _blobs(g) -> list:
    """白黒の図面 → 文字の塊の枠 [(x0, y0, x1, y1)]。長い線は除く。「8」「14」のようにぽつんと1つだけある数字も拾える"""
    import cv2
    import numpy as np
    st = cv2.connectedComponentsWithStats((g < 150).astype(np.uint8) * 255, connectivity=8)[2][1:]
    big = sorted((int(x), int(y), int(w), int(h)) for x, y, w, h, a in st if 14 <= h <= 70 and w <= 70 and a >= 12 and not (w < 4 and h > 60))
    used, out = set(), []
    for i, (x, y, w, h) in enumerate(big):
        if i in used:
            continue
        used.add(i)
        x0, y0, x1, y1, n = x, y, x + w, y + h, 1
        while True:
            hit = [j for j in range(i + 1, len(big)) if j not in used and x0 - 2 <= big[j][0] <= x1 + h * 0.75
                   and abs(big[j][1] + big[j][3] / 2 - (y0 + y1) / 2) < h * 0.35 and 0.6 < big[j][3] / h < 1.6]
            if not hit:
                break
            for j in hit:
                X, Y, W, H = big[j]
                used.add(j)
                x1, y0, y1, n = max(x1, X + W), min(y0, Y), max(y1, Y + H), n + 1
        if n <= 9 and x1 - x0 < h * 9:
            out.append((x0, y0, x1, y1))
    return out


def second(pdf: Path, first: dict) -> Optional[dict]:
    """2つ目の読み方: 文字の塊を1つずつ切り出して読む(1つ目は、離れた所に1つだけある短い数字を見落とすため)。
    文字が線で描かれた PDF もあるので、1つ目が PDF の文字だった時は OCR も足す。数字は全部合わせる"""
    import cv2
    import numpy as np
    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf
    f = _engine()
    if not f:
        return None
    t0, nums = time.time(), set(first.get("nums") or [])
    if first.get("src") == "text":
        nums |= set((read(pdf, text_ok=False) or {}).get("nums") or [])
    with PDF, pymupdf.open(pdf) as doc:
        page = doc[0]
        long = max(page.rect.width, page.rect.height) / 72
        pix = page.get_pixmap(dpi=int(min(300, 7800 / long)), colorspace=pymupdf.csGRAY)
        g = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.stride)[:, :pix.w].copy()
    texts = []
    for im in (g, np.ascontiguousarray(np.rot90(g, -1))):
        for x0, y0, x1, y1 in _blobs(im):
            p, q = max(4, int((y1 - y0) * 0.3)), max(6, int((y1 - y0) * 0.5))
            c = cv2.copyMakeBorder(im[max(0, y0 - p):y1 + p, max(0, x0 - q):x1 + q], 6, 6, 14, 14, cv2.BORDER_CONSTANT, value=255)
            texts += f(cv2.cvtColor(c, cv2.COLOR_GRAY2BGR), False)
    return {**first, "src": "two", "nums": sorted(nums | set(numbers(texts))), "at": datetime.now().isoformat(timespec="seconds"), "sec2": round(time.time() - t0, 1)}


def _tiles(w: int, h: int, size: int = 1600, lap: int = 200):
    def cut(n):
        if n <= size:
            return [(0, n)]
        k = -(-(n - lap) // (size - lap))
        step = (n - size) / (k - 1)
        return [(int(i * step), int(i * step) + size) for i in range(k)]
    return [(x0, y0, x1, y1) for y0, y1 in cut(h) for x0, x1 in cut(w)]


def read(pdf: Path, ocr: bool = True, dpi: int = 200, text_ok: bool = True) -> Optional[dict]:
    """1ページ → {"v","src","nums","at"}。OCR が要るのに ocr=False なら None。text_ok=False = 文字があっても OCR で読む"""
    import numpy as np
    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf
    now = datetime.now().isoformat(timespec="seconds")
    with PDF, pymupdf.open(pdf) as doc:
        page = doc[0]
        text = page.get_text()
        if text_ok and len(text.strip()) > MIN_TEXT:
            return {"v": VERSION, "src": "text", "nums": numbers(w[4] for w in page.get_text("words")), "at": now}
        if not ocr:
            return None
        f = _engine()
        if not f:
            return None
        t0 = time.time()
        long = max(page.rect.width, page.rect.height) / 72
        pix = page.get_pixmap(dpi=int(min(dpi, 5200 / long)))             # A1 でも大きくなりすぎない
        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w, pix.n)[:, :, :3][:, :, ::-1].copy()
    texts = []
    for im in (img, np.ascontiguousarray(np.rot90(img, -1))):             # 縦書きの寸法(下から上へ読む)は時計回りに90度回して読む
        for x0, y0, x1, y1 in _tiles(im.shape[1], im.shape[0]):
            texts += f(np.ascontiguousarray(im[y0:y1, x0:x1]))
    return {"v": VERSION, "src": "ocr", "nums": numbers(texts), "at": now, "sec": round(time.time() - t0, 1)}


# ---------------------------------------------------------------- 照合
def _dims(rec: dict) -> list:
    d = rec.get("dimensions") or {}
    v = [d.get("diameter_mm"), d.get("length_mm")] if d.get("diameter_mm") and d.get("length_mm") else (d.get("finished_sizes") or [])
    out = []
    for x in v:
        try:
            out.append(float(x))
        except (TypeError, ValueError):
            pass
    return out


def _by_hand(rec: dict) -> bool:
    """外形寸法を人が直した図面(人の値が正しいので、印は付けない)"""
    return any(re.search(r"dimensions|size|diameter_mm|length_mm|寸法|サイズ", str(x.get("path") or x.get("field") or x.get("key") or "")) for x in rec.get("fact_edits") or [])


def confirmed(rec: dict) -> bool:
    """人が「寸法確認」をダブルクリックで消した図面で、その後 外形寸法が変わっていないか(2026-12-23 ユーザー指示)"""
    ok = (rec.get("dimcheck") or {}).get("ok")
    return bool(ok) and ok.get("dims") == _dims(rec)


def set_ok(rec: dict, ok: bool, by: str = "") -> None:
    """確かめた印を付ける / 外す。値(寸法・見積)は変えない"""
    c = rec.setdefault("dimcheck", {})
    c.pop("ok", None)
    if ok:
        c["ok"] = {"dims": _dims(rec), "at": datetime.now().isoformat(timespec="seconds"), "by": by}


def view(rec: dict) -> Optional[dict]:
    """図面の数字に見つからない外形寸法があれば {"miss": [...], "src"}。無ければ None"""
    c = rec.get("dimcheck") or {}
    if c.get("src") != "two":                        # 1つ目の読み方で見つからない物は、2つ目(文字の塊を1つずつ)でも確かめてから印を付ける(loop)
        return None
    if confirmed(rec):
        return None
    miss = _miss(rec, MIN_NUMS)
    return {"miss": miss, "src": c.get("src")} if miss else None


def _miss(rec: dict, least: int) -> list:
    nums = (rec.get("dimcheck") or {}).get("nums") or []
    if len(nums) < least or _by_hand(rec):
        return []
    def found(x):                                     # 小数点が読めなかった物(43.1 → 431)も同じ数字とみる
        d = f"{x:g}".replace(".", "").lstrip("0")
        return any(abs(x - n) < 0.0051 for n in nums) or ("." in f"{x:g}" and d != "" and float(d) in nums)
    return [x for x in _dims(rec) if not found(x)]


def needs(rec: dict) -> bool:
    return ((rec.get("extraction") or {}).get("status") not in (None, "TODO", "SKIP") and rec.get("quote_target") is not False
            and rec.get("page_kind") in (None, "drawing", "assembly_drawing") and bool(_dims(rec)) and ((rec.get("dimcheck") or {}).get("v") != VERSION or _need2(rec)))


def _need2(rec: dict) -> bool:
    """1つ目の読み方(PDF の文字か OCR)では見つからず、まだ2つ目で確かめていない"""
    return (rec.get("dimcheck") or {}).get("src") != "two" and bool(_miss(rec, 0))


def loop(lock) -> None:
    """解析が終わった図面を、裏で1枚ずつ読む"""
    from . import ai_order, store
    time.sleep(90)
    skip: set = set()
    while True:
        todo, p = [], None
        try:
            since = (datetime.now() - timedelta(days=30)).isoformat()          # 解析済みフォルダへ移った物も、30日以内の図面は見る。新しい順
            todo = [(at, p) for p, rec in store.load_many(store.iter_json("all"), cached=True) if p not in skip and needs(rec)
                    and (at := str((rec.get("provenance") or {}).get("input_at") or (rec.get("extraction") or {}).get("at") or "")) > since] if ai_order.load()["preread"] else []
            todo = [p for _, p in sorted(todo, key=lambda x: x[0], reverse=True)]
            if not todo:
                time.sleep(60)
                continue
            for p in todo[:20]:
                pdf, t0 = p.with_suffix(".pdf"), time.time()
                now = store.load(p)
                res = None if not pdf.exists() else now["dimcheck"] if (now.get("dimcheck") or {}).get("v") == VERSION else read(pdf, ocr=False)
                try:                                     # OCR は別のプログラムで(部品が落ちても見積アプリは落ちない)
                    if res is None and pdf.exists():
                        res = ocr_proc.call("dim", pdf=str(pdf))
                    if res and _need2({**now, "dimcheck": res}):
                        res = ocr_proc.call("dim2", pdf=str(pdf), first=res)
                except ocr_proc.Crash as ex:
                    res = {"v": VERSION, "src": "two", "nums": [], "at": datetime.now().isoformat(timespec="seconds"), "error": str(ex)}
                    print(f"寸法の照合を飛ばしました(この図面はもう試しません) {p.stem}: {ex}")
                except ocr_proc.Off:                     # この PC では OCR が動かない。「OCR を直す」の後は続きから
                    time.sleep(20)
                    continue
                if res is None:                          # PDF が無い・OCR の部品が無い(下読みが知らせる)→ 起動し直すまで見ない
                    skip.add(p)
                    continue
                with lock:
                    try:
                        rec = store.load(p)
                    except FileNotFoundError:
                        continue
                    keep = (rec.get("dimcheck") or {}).get("ok")
                    rec["dimcheck"] = {**{k: v for k, v in res.items() if k != "ok"}, **({"ok": keep} if keep else {})}   # 読み直しても、人が確かめた印は残す
                    store.save(p, rec)
                m = view(rec)
                if m:
                    print(f"寸法の照合 {p.stem}: 図面の数字に見つからない寸法 {'・'.join(f'{x:g}' for x in m['miss'])}(一覧のサイズに「寸法確認」)")
                time.sleep(max(1.0, min(60.0, time.time() - t0)))
        except Exception as ex:  # noqa: BLE001
            if todo and not p.exists():                  # 読んでいる間に、図面が解析済みのフォルダへ移った・消された → 次の回に新しい場所で読む
                time.sleep(5)
                continue
            print(f"寸法の照合で失敗(アプリの修正が必要): {type(ex).__name__}: {ex}")
            time.sleep(300)
