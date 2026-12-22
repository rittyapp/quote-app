"""買値資料（FAX見積書）から相場データを作る。

    python tools/build_market.py scan
    python tools/build_market.py select --limit 300
    python tools/build_market.py ocr --workers 8
    python tools/build_market.py extract
    python tools/build_market.py all --limit 300 --workers 8

OCRは market/ocr/*.json.gz にキャッシュする。既存キャッシュは再利用する。
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import io
import json
import os
import re
import sys
import time
import unicodedata
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from quote.paths import BUY as SRC  # noqa: E402  2026-10-22 フォルダ整理で【5】仕入れ見積もり へ(統括AIが修正)
MARKET = ROOT / "market"
OCR_DIR = MARKET / "ocr"
INVENTORY = MARKET / "inventory.json"
SOURCES = MARKET / "sources.csv"

def _book():
    from quote.market import SupplierBook
    return SupplierBook.load()


def _supplier_group(name: str) -> str:
    import unicodedata
    t = unicodedata.normalize("NFKC", name)
    for key in ("白銅", "松本", "ユーピー", "ミクロ", "ヤマカタ", "シンクス", "アカホシ", "大栄", "山田ゴム", "幡手"):
        if key in t:
            return key
    return "その他"


def _date_from_name(name: str) -> str:
    m = re.search(r"(\d{17})", name)
    if not m:
        return ""
    try:
        return datetime.strptime(m.group(1)[:8], "%Y%m%d").strftime("%Y-%m-%d")
    except ValueError:
        return ""


def cmd_scan(_a) -> int:
    import fitz
    book = _book()
    rows = []
    files = sorted(p for p in SRC.glob("*.pdf"))
    for i, path in enumerate(files, 1):
        try:
            with fitz.open(path) as doc:
                npages = doc.page_count
        except Exception:
            npages = 0
        sup = book.match_filename(path.name)
        rows.append({
            "file": path.name,
            "pages": npages,
            "date": _date_from_name(path.name),
            "supplier_key": sup.key if sup else "",
            "supplier_name": sup.name if sup else "",
            "group": _supplier_group(sup.name) if sup else "その他",
            "target": sup.target if sup else 1,
        })
        if i % 500 == 0:
            print(f"  {i}/{len(files)}", flush=True)
    MARKET.mkdir(parents=True, exist_ok=True)
    INVENTORY.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(rows)} PDF / {sum(r['pages'] for r in rows)} ページ -> {INVENTORY}")
    return 0


def _load_inventory() -> list[dict]:
    if not INVENTORY.exists():
        raise SystemExit("inventory.json がありません。先に scan を実行してください。")
    return json.loads(INVENTORY.read_text(encoding="utf-8"))


def _evenly(rows: list[dict], n: int) -> list[dict]:
    if n <= 0 or not rows:
        return []
    if len(rows) <= n:
        return rows
    step = len(rows) / n
    return [rows[min(len(rows) - 1, int(i * step))] for i in range(n)]


def _file_prefix(file: str) -> str:
    s = re.sub(r"\.pdf$", "", file, flags=re.I)
    s = re.sub(r"[-_ ]?\d{8,}.*$", "", s)
    return s.strip(" -_")


def _select_key(r: dict) -> str:
    name = unicodedata.normalize("NFKC", r.get("supplier_name") or "")
    for label in ("白銅", "松本", "ユーピー", "ミクロ", "ヤマカタ",
                  "シンクス", "アカホシ", "大栄", "山田ゴム", "幡手"):
        if label in name:
            return label
    key = (r.get("supplier_key") or "").strip()
    if key:
        return "id:" + key
    if re.fullmatch(r"\d{17}\.pdf", r["file"]):
        return "松本"
    p = _file_prefix(r["file"])
    return "prefix:" + p if p else "unknown"


def cmd_select(a) -> int:
    """1社に偏らず、ファイル名頭の取引先ごとに均等に選ぶ。"""
    inv = _load_inventory()
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in inv:
        if not r.get("pages"):
            continue
        # 19桁接頭辞+日時は顧客の注文書（仕入先見積ではない）
        if re.match(r"^\d{19}-", r["file"]):
            continue
        groups[_select_key(r)].append(r)
    for rows in groups.values():
        rows.sort(key=lambda r: (r.get("date", ""), r["file"]))

    limit = int(a.limit)
    keys = sorted(groups, key=lambda k: (-len(groups[k]), k))
    if limit <= len(keys):
        chosen = _evenly(keys, limit)
        counts = {k: 1 for k in chosen}
    else:
        counts = {k: 1 for k in keys}
        if "松本" in groups:
            counts["松本"] = min(8, len(groups["松本"]))
        total = sum(counts.values())
        while total > limit:
            k = max((k for k in keys if counts[k] > 1), key=lambda k: counts[k])
            counts[k] -= 1
            total -= 1
        while total < limit:
            progressed = False
            for k in keys:
                cap = min(6, len(groups[k]))
                if counts[k] < cap:
                    counts[k] += 1
                    total += 1
                    progressed = True
                    if total >= limit:
                        break
            if not progressed:
                break

    selected: list[dict] = []
    for k in keys:
        if counts.get(k, 0) <= 0:
            continue
        for r in _evenly(groups[k], counts[k]):
            selected.append({**r, "page": 1, "group": k})
    selected = selected[:limit]

    MARKET.mkdir(parents=True, exist_ok=True)
    with SOURCES.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["file", "page", "pages", "date", "supplier_key", "supplier_name", "group", "target"])
        w.writeheader()
        for r in selected:
            w.writerow({k: r.get(k, "") for k in w.fieldnames})
    print(f"{len(selected)} ページ / {len(groups)} 社 -> {SOURCES}")
    print("  " + ", ".join(f"{k}:{v}" for k, v in Counter(r["group"] for r in selected).most_common(15)))
    return 0


def _cache_path(file: str, page: int) -> Path:
    h = hashlib.md5(f"{file}|{page}".encode("utf-8")).hexdigest()[:16]
    stem = re.sub(r"[^0-9A-Za-z_-]+", "_", Path(file).stem)[:40]
    return OCR_DIR / f"{stem}_{page}_{h}.json.gz"


def _ocr_worker(job: tuple[str, int, str]) -> tuple[str, int, str, int, float]:
    file, page, out_path = job
    t0 = time.time()
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    os.environ.setdefault("MKL_NUM_THREADS", "1")
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    import fitz
    import numpy as np
    from PIL import Image
    from rapidocr import RapidOCR

    path = SRC / file
    with fitz.open(path) as doc:
        pg = doc[page - 1]
        pix = pg.get_pixmap(dpi=150)
        img = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
    ocr = RapidOCR(params={"Global.log_level": "error", "Rec.lang_type": "japan"})
    out = ocr(np.array(img))
    rows = []
    boxes = getattr(out, "boxes", None)
    txts = getattr(out, "txts", None)
    scores = getattr(out, "scores", None)
    if boxes is not None and txts is not None:
        for box, txt, score in zip(boxes, txts, scores if scores is not None else [None] * len(txts)):
            xs = [float(p[0]) for p in box]
            ys = [float(p[1]) for p in box]
            rows.append({
                "x0": round(min(xs)), "y0": round(min(ys)), "x1": round(max(xs)), "y1": round(max(ys)),
                "cx": round(sum(xs) / 4), "cy": round(sum(ys) / 4),
                "text": str(txt), "score": round(float(score), 3) if score is not None else None,
            })
    payload = {
        "file": file, "page": page, "w": img.width, "h": img.height,
        "rows": rows,
        "engine": "rapidocr-japan",
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(out_path, "wt", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    return file, page, "ok", len(rows), time.time() - t0


def cmd_ocr(a) -> int:
    if not SOURCES.exists():
        raise SystemExit("sources.csv がありません。先に select を実行してください。")
    with SOURCES.open(encoding="utf-8-sig", newline="") as f:
        sources = list(csv.DictReader(f))
    OCR_DIR.mkdir(parents=True, exist_ok=True)
    jobs = []
    cached = 0
    for s in sources:
        page = int(s.get("page") or 1)
        out = _cache_path(s["file"], page)
        if out.exists() and not a.force:
            cached += 1
            continue
        jobs.append((s["file"], page, str(out)))
    print(f"対象 {len(sources)} / キャッシュ {cached} / OCR {len(jobs)}")
    failures = 0
    done = 0
    t0 = time.time()
    with ProcessPoolExecutor(max_workers=max(1, int(a.workers))) as ex:
        futs = {ex.submit(_ocr_worker, j): j for j in jobs}
        for fut in as_completed(futs):
            file, page, _out = futs[fut]
            try:
                _f, _p, status, nrows, secs = fut.result()
                done += 1
                print(f"  [{done}/{len(jobs)}] {status:3} {nrows:3}行 {secs:5.1f}s {file} p{page}", flush=True)
            except Exception as e:
                failures += 1
                print(f"  [NG] {file} p{page}: {e}", flush=True)
    print(f"完了 {done} / 失敗 {failures} / {time.time() - t0:.0f}s")
    return 1 if failures else 0


def _load_cache(file: str, page: int) -> Optional[dict]:
    p = _cache_path(file, page)
    if not p.exists():
        return None
    with gzip.open(p, "rt", encoding="utf-8") as f:
        return json.load(f)


def cmd_extract(_a) -> int:
    from quote.market import (SupplierBook, extract_page, load_process_config,
                              write_records, record_row)
    if not SOURCES.exists():
        raise SystemExit("sources.csv がありません。先に select を実行してください。")
    with SOURCES.open(encoding="utf-8-sig", newline="") as f:
        sources = list(csv.DictReader(f))
    book = SupplierBook.load()
    cfg = load_process_config()
    records = []
    missing = []
    for s in sources:
        page = int(s.get("page") or 1)
        ocr = _load_cache(s["file"], page)
        if not ocr:
            missing.append((s["file"], page))
            continue
        text = "\n".join(str(r.get("text", "")) for r in ocr.get("rows", []))
        sup = book.match_filename(s["file"]) or book.match_text(text)
        recs = extract_page(ocr, sup, cfg)
        scores = [float(r.get("score") or 0) for r in ocr.get("rows", []) if r.get("score") is not None]
        for r in recs:
            r["source_file"] = s["file"]
            r["page"] = page
            r["ocr_score_min"] = min(scores) if scores else None
            r["ocr_score_mean"] = round(sum(scores) / len(scores), 3) if scores else None
        records.extend(recs)
    jl, cp = write_records(records)
    base = [r for r in records if r.get("base_comparable")]
    matchable = [r for r in base if r.get("matchable")]
    print(f"ページ {len(sources) - len(missing)} / 明細 {len(records)} / 基本 {len(base)} / 照合可 {len(matchable)}")
    print(f" -> {jl}\n -> {cp}")
    if missing:
        print(f"OCR未処理 {len(missing)} ページ（先に ocr）")
    by_sup = Counter(r.get("supplier_name", "") for r in records)
    for name, n in by_sup.most_common(15):
        print(f"  {n:4} {name}")
    review = [r for r in records if (not r.get("matchable")) or r.get("flags")]
    if review:
        rp = MARKET / "review.csv"
        rows = [record_row(r) for r in review]
        with rp.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        print(f"要確認 {len(review)} 件 -> {rp}")
    return 0


def cmd_all(a) -> int:
    if not INVENTORY.exists():
        cmd_scan(a)
    cmd_select(a)
    cmd_ocr(a)
    return cmd_extract(a)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("scan", "select", "ocr", "extract", "all"):
        p = sub.add_parser(name)
        p.add_argument("--limit", type=int, default=300)
        p.add_argument("--workers", type=int, default=8)
        p.add_argument("--force", action="store_true")
    a = ap.parse_args()
    return {"scan": cmd_scan, "select": cmd_select, "ocr": cmd_ocr, "extract": cmd_extract, "all": cmd_all}[a.cmd](a)


if __name__ == "__main__":
    raise SystemExit(main())
