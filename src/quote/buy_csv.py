"""仕入先FAX一括解析の行を CSV に出す(2026-12-24 ユーザー指示)。仕入先ごと・客先ごとに1ファイル、まとめて zip"""
from __future__ import annotations

import csv
import io
import re
import unicodedata
import zipfile
from datetime import datetime
from pathlib import Path

from . import buy_quotes as bq

HEAD = ["仕入先", "客先", "受信日時", "日付", "図番", "品名", "材質", "サイズ", "数量", "単価", "金額", "含む範囲", "状態", "資料", "ページ"]


def _safe(v):
    """Excel が式として動かす文字で始まる物は、文字のままにする"""
    s = "" if v is None else str(v).replace("\r", " ").replace("\n", " ")
    return "'" + s if s[:1] in ("=", "+", "@") or (s[:1] == "-" and not re.fullmatch(r"-[\d.,]+", s)) else s


def _n(v):
    x = bq._num(v)
    return "" if x is None else int(x) if x == int(x) else x


def customers() -> dict:
    """図面のフォルダ → 客先"""
    from . import page_index
    return {r["folder"]: r["customer"] for r in page_index.rows("all") if r.get("folder") and r.get("customer")}


def export(ids: list, by: str) -> tuple:
    """(ファイル名, 中身)。1社だけなら CSV、2社以上なら zip"""
    from . import buy5_batch as b5
    want = {str(i) for i in ids}
    rows = [r for r in bq.view()["rows"] if r["id"] in want]
    if not rows:
        raise ValueError("出す行がありません")
    cust, groups = customers(), {}
    for r in rows:
        c = cust.get(r.get("folder") or "") or ""
        q, u = bq._num(r.get("qty")), bq._num(r.get("unit_price"))
        at = b5.stamp(Path(str(r.get("file") or "")).name) or ""
        line = [_safe(r.get("supplier")), _safe(c), at.replace("T", " ").replace("-", "/"), _safe(r.get("date")), *(_safe(r.get(k)) for k in ("drawing_no", "name", "grade", "size")),
                _n(q), _n(u), _n(q * u) if q and u else "", _safe(r.get("scope_label")), {"図面なし": "合う図番なし"}.get(r["status"], r["status"]), _safe(r.get("file_label")), r.get("page") or ""]
        groups.setdefault((c or "客先不明") if by == "customer" else r.get("supplier") or "仕入先不明", []).append(line)
    day, files = f"{datetime.now():%y%m%d}", {}
    for g, ls in sorted(groups.items()):
        b = io.StringIO()
        w = csv.writer(b, lineterminator="\r\n")
        w.writerow(HEAD)
        w.writerows(ls)
        s = re.sub(r'[\\/:*?"<>|&#%\x00-\x1f]', "_", unicodedata.normalize("NFKC", g)).strip(" .")[:60] or "不明"
        nm, i = f"{s}_{day}.csv", 2
        while nm.lower() in {x.lower() for x in files}:
            nm, i = f"{s}_{i}_{day}.csv", i + 1
        files[nm] = b.getvalue().encode("utf-8-sig")
    if len(files) == 1:
        return next(iter(files.items()))
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as f:
        for k, v in files.items():
            f.writestr(k, v)                                             # 日本語の名前は、Python が UTF-8 の印を付ける
    return f"{'客先' if by == 'customer' else '仕入先'}ごとの見積_{day}.zip", z.getvalue()
