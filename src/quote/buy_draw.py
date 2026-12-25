"""仕入先の資料から「図面」のページを見分け、自動見積もりに入れる(2026-12-24 ユーザー指示)

- 見分け方: 外枠の線が、紙の縦にも横にも大きく通っているページ = 図面。見積書・注文書の表は、片方向が短い。AI も OCR も使わない(1枚 約0.02秒)
- 結果は db/buy_pages.jsonl(資料ごとに1行: ページ数と図面のページ)。1回見た資料はもう見ない。読むのは別のプログラム(優先度は低い)
- 自動見積もりに入れた物は db/buy_sent.jsonl。同じページは2回入れられない
"""
from __future__ import annotations

import contextlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from . import buy_quotes as bq, fresh

PAGES, SENT = bq.DB / "buy_pages.jsonl", bq.DB / "buy_sent.jsonl"
MAX_ONCE, CHUNK, EVERY = 50, 40, 600
_LOCK = threading.Lock()                                                 # 入れる処理は1つずつ(2台から同時に押しても1回だけ)
_WAKE = threading.Event()
_M: dict = {}
RUN: dict = {"left": 0}


class Off(Exception):
    """この PC では画像の部品(OpenCV)が動かない"""


# ───────── 見分ける(別のプログラムの中で動く) ─────────
def is_drawing(page) -> bool:
    import cv2
    import fitz
    import numpy as np
    r = max(page.rect.width, page.rect.height) or 1
    px = page.get_pixmap(matrix=fitz.Matrix(1000 / r, 1000 / r), colorspace=fitz.csGRAY)
    b = (np.frombuffer(px.samples, np.uint8).reshape(px.h, px.stride)[:, :px.w] < 230).astype(np.uint8)
    longest, count = [], 0
    for k, size in ((0, px.w), (1, px.h)):                               # 横の線・縦の線。FAX の少しの傾きは、線を太らせて吸収する
        n = int(size * .1)
        box = lambda t, ln: np.ones((t, ln) if k == 0 else (ln, t), np.uint8)   # noqa: E731,B023
        m = cv2.dilate(cv2.erode(cv2.dilate(b, box(5, 1)), box(1, n)), box(5, n))
        st = cv2.connectedComponentsWithStats(m)[2][1:]
        ls = [s[2 if k == 0 else 3] / size for s in st]
        longest.append(max(ls, default=0))
        count += sum(x > .45 for x in ls)
    lo, hi = sorted(longest)
    return bool(lo >= .74 or (lo >= .64 and hi >= .75 and count <= 9))


# ───────── 記録 ─────────
def _read(path: Path, key: Callable) -> dict:
    mt = fresh.mtime_ns(path)
    c = _M.get(str(path))
    if c and c[0] == mt:
        return c[1]
    out = {}
    try:
        for ln in path.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(ln)
                out[key(r)] = r
            except (ValueError, KeyError):
                continue
    except OSError:
        pass
    _M[str(path)] = (mt, out)
    return out


def _append(path: Path, rows: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    fresh.forget(path)
    _M.pop(str(path), None)


def docs() -> dict:
    """資料(【5】からの場所) → {"n": ページ数, "d": [図面のページ]}"""
    return _read(PAGES, lambda r: r["k"])


def sent() -> dict:
    """(資料, ページ) → 自動見積もりに入れた記録"""
    return _read(SENT, lambda r: (r["k"], int(r["p"])))


def dup_files(human: set, now: Optional[set] = None) -> dict:
    """中身が全く同じ資料 {数えない方: 残す方}。残すのは 人が直した行がある物 → 画面から入れた物 → 名前の短い物(「- コピー」でない方)。ファイルは消さない(2026-12-24 ユーザー指示: 重複して数えない)。now = 今あるファイル(もう無い物を残す方に選ばない)"""
    pg, by = bq.buy5_progress(), {}
    for k, d in docs().items():
        s = d.get("s") or (pg.get(Path(k).name) or {}).get("sha")
        if s:
            by.setdefault(s, []).append(k)
    out = {}
    for ks in by.values():
        if len(ks) > 1:
            ks.sort(key=lambda k: (now is not None and k not in now, k not in human, not k.startswith(bq.IMPORT_DIR_NAME + "/"), not k.startswith(bq.DONE_DIR_NAME + "/"), len(k), k))
            out.update({k: ks[0] for k in ks[1:] if not (now is not None and k not in now and k in human)})
    return out


def sig() -> tuple:
    return fresh.mtime_ns(PAGES), fresh.mtime_ns(SENT)


# ───────── まだ見ていない資料を見る ─────────
def _todo() -> list:
    from . import buy5_batch as b5
    pg = bq.buy5_progress()
    have = {k for k, d in docs().items() if "s" in d or (pg.get(Path(k).name) or {}).get("sha")}       # 中身の印(sha)がどこにも無い物は、もう一度見る
    fs = b5._files(bq.BUY, False) + b5._files(bq.BUY / bq.IMPORT_DIR_NAME, True) + b5._files(bq.BUY / bq.DONE_DIR_NAME, True)
    out = [(p.relative_to(bq.BUY).as_posix(), p) for n, p in fs if n.lower().endswith(".pdf")]
    return sorted((x for x in out if x[0] not in have), key=lambda x: b5.stamp(x[1].name) or "", reverse=True)


def look(todo: list) -> int:
    """資料を見て記録する。見た数"""
    kw = {"creationflags": 0x08000000 | 0x40} if sys.platform == "win32" else {}      # 窓なし・優先度「低」
    n = 0
    for i in range(0, len(todo), CHUNK):
        part = todo[i:i + CHUNK]
        RUN["left"] = len(todo) - i
        r = subprocess.run([sys.executable, "-W", "ignore", str(Path(__file__).with_name("buy_draw_child.py"))], input="".join(json.dumps([k, str(p)]) + "\n" for k, p in part), capture_output=True, text=True,
                           encoding="ascii", errors="replace", timeout=900, **kw)
        if not r.stdout.startswith("ready"):
            raise Off((r.stderr or "").strip().splitlines()[-1:] or ["起動できません"])
        rows = [json.loads(x) for x in r.stdout.splitlines() if x.startswith("{") and x.endswith("}")]
        if len(rows) < len(part):                                        # 途中で落ちた: 落とした資料は飛ばして、次から続ける
            bad = part[len(rows)]
            rows.append({"k": bad[0], "n": 0, "d": [], "s": "", "error": "読んでいる途中で止まった"})
        _append(PAGES, rows)
        n += len(rows)
        time.sleep(.2)
    RUN["left"] = 0
    return n


def wake() -> None:
    _WAKE.set()


def loop() -> None:
    time.sleep(60)
    from . import buy5_batch as b5
    last = None
    while True:
        try:
            s = b5.folder_sig()[:-3]                                     # フォルダの中身が変わった時だけ数える
            if s != last:
                t = _todo()
                if t:
                    k = look(t)
                    if k >= 20:
                        d = docs()
                        print(f"仕入先の資料 {k} 件から図面のページを見分けました(図面 {sum(len(x['d']) for x in d.values())} 枚)")
                if not _todo():
                    last = s
        except Off as ex:
            RUN["left"] = 0
            print(f"仕入先の資料から図面を見分ける部品が動かないので、この PC では見分けません(ほかの機能は使えます): {ex}")
            return
        except Exception as ex:  # noqa: BLE001
            RUN["left"] = 0
            print(f"[!] 仕入先の資料から図面を見分ける処理で失敗(アプリの修正が必要): {type(ex).__name__}: {ex}")
        _WAKE.wait(EVERY)
        _WAKE.clear()


# ───────── 自動見積もりに入れる ─────────
def _name(k: str, p: int, n: int) -> str:
    s = unicodedata.normalize("NFKC", Path(k).stem)
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", s).strip(" ._") or "仕入図"
    return s + (f"-{p}" if n > 1 else "") + ".pdf"


def to_quote(items: list, by: str, lock=None, pc=None) -> dict:
    """[(資料, ページ)] を1枚ずつの PDF にして取り込む(【1】は通さない)。lock = 図面の保存の LOCK(1枚ごとに取る。間にほかの人の操作を通す)。もう入れた物は飛ばす"""
    import fitz
    from . import ingest, page_index
    from .pdf_lock import PDF
    if len(items) > MAX_ONCE:
        raise ValueError(f"一度に入れられるのは {MAX_ONCE} 枚までです(選んだ数 {len(items)} 枚)。解析AIの使いすぎを防ぐためです")
    made, new, skip, same, errors = [], [], 0, 0, []
    with _LOCK:
        root = bq.BUY.resolve()
        for k, p in dict.fromkeys((str(a).replace("\\", "/"), int(b)) for a, b in items):
            if (k, p) in sent():
                skip += 1
                continue
            src = (bq.BUY / k).resolve()
            if root not in src.parents or src.suffix.lower() != ".pdf" or not src.is_file():
                errors.append(f"{Path(k).name}: 資料が見つかりません")
                continue
            tmp = Path(tempfile.mkdtemp(prefix="buyfig_"))
            try:
                with PDF, fitz.open(src) as d:
                    n = d.page_count
                    if not 1 <= p <= n:
                        raise ValueError(f"{p} ページがありません")
                    with fitz.open() as one:
                        one.insert_pdf(d, from_page=p - 1, to_page=p - 1)
                        data = one.tobytes()
                f = tmp / _name(k, p, n)
                f.write_bytes(data)
                with lock or contextlib.nullcontext():
                    js = ingest.ingest_pdf(f, pc=pc)
                    for j in js:
                        rec = json.loads(j.read_text(encoding="utf-8"))
                        rec.setdefault("provenance", {})["buy_src"] = {"file": k, "page": p}      # 一覧の「仕入図」の印
                        j.write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    if js:
                        page_index.touch(js[0].parent)
                same += not js
                made += js
                r = {"k": k, "p": p, "at": datetime.now().isoformat(timespec="seconds"), "by": by, "id": js[0].stem if js else None}
                _append(SENT, [r])                                       # 1枚ごとに書く(途中で止まっても、入れた物は2回入らない)
                new.append(r)
            except Exception as ex:  # noqa: BLE001
                errors.append(f"{Path(k).name} {p}ページ: {ex}")
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
    return {"made": made, "new": new, "skip": skip, "same": same, "errors": errors}
