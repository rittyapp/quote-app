"""書類ページの種類を OCR の文字から判定する(見積書・見積依頼・注文書・図面…)。

ユーザー 2026-10-22: 「図面だと思っていたのが金額表の方が多かった。図面だけ・見積書だけで分けて見たい」
→ 読み取りAIの抽出データに『ページの種類』が無かったので、統括AIが OCR の文字から推定する。
  今後の抽出では読み取りAIが market/pages.jsonl に page_kind を書く(書き方は 【6】DATA/docs/買値抽出の手順.md)。
  そちらがある時はそちらを優先し、無い時だけこの推定を使う。

種類のコード(【2】見積もり中 の page_kind と同じ言葉を使う。仕入側にしか無い物は足している):
"""
from __future__ import annotations

import re
from typing import Optional

KINDS = {
    "supplier_quote": "見積書(仕入先から)",
    "quote_request": "見積依頼(当社から・回答の書き込みあり含む)",
    "order_doc": "注文書",
    "order_ack": "注文請書",
    "delivery": "納品書",
    "invoice": "請求書",
    "drawing_priced": "図面(価格の書き込みあり)",
    "drawing": "図面",
    "correspondence": "連絡・確認",
    "other": "その他",
}

# (種類, 題名に出る言葉)  上から優先。題名はページ上部(高さの35%まで)を重く見る
TITLES = [
    ("order_ack", r"注\s*文\s*請\s*書|注文請書|受注確認"),
    ("delivery", r"納\s*品\s*書"),
    ("invoice", r"請\s*求\s*書"),
    ("order_doc", r"注\s*文\s*書|注文連絡書|発注書"),
    ("quote_request", r"見積(もり)?をお願い|見積依頼|御見積依頼|見積(もり)?お願い"),
    ("supplier_quote", r"御\s*見\s*積\s*書|見\s*積\s*書|お見積り?回答|御見積回答|見積回答|お見積書|見積番号|御見積金額"),
    ("correspondence", r"ファッ?ク?ス連絡|FAX発信|FAX送信|連\s*絡\s*書|ご確認|確認お願い"),
]
DRAWING_WORDS = r"尺\s*度|SCALE|第三角法|三角法|投影|TOLERANCE|普通許容差|一般公差|DRAWING|DWG|図\s*番|MATERIAL|表面処理|FINISH|設\s*計|製\s*図|検\s*図|承\s*認|改\s*訂|REV|部品番号|品\s*名|材\s*質"
DIM = r"^(?:[φΦ⌀]?\d+(?:\.\d+)?|R\d+(?:\.\d+)?|C\d(?:\.\d+)?|M\d+(?:×[\d.]+)?|[±+\-]\d?\.\d+)$"
PRICE_WORDS = r"単\s*価|金\s*額|合\s*計|小\s*計|¥|￥|円|@\s*\d|税抜|消費税"


def classify(ocr: dict) -> dict:
    """ocr = market/ocr/*.json.gz の中身({w, h, rows:[{text, cy, score…}]})。戻り値 {kind, label, score, evidence}"""
    rows = ocr.get("rows") or []
    h = float(ocr.get("h") or 1)
    top = " ".join(r.get("text", "") for r in rows if (r.get("cy") or 0) < h * 0.35)
    full = " ".join(r.get("text", "") for r in rows)
    ev: list[str] = []
    title_kind: Optional[str] = None
    for kind, pat in TITLES:
        m = re.search(pat, top) or (kind != "correspondence" and re.search(pat, full))
        if m:
            title_kind = kind
            ev.append(f"題名『{m.group(0)}』")
            break
    dw = re.findall(DRAWING_WORDS, full, flags=re.I)
    dims = sum(1 for r in rows if re.match(DIM, (r.get("text") or "").strip()))
    prices = re.findall(PRICE_WORDS, full)
    dim_ratio = dims / max(len(rows), 1)
    drawing_score = len(set(w.upper().replace(" ", "") for w in dw)) + (3 if dim_ratio > 0.25 else 1 if dim_ratio > 0.12 else 0)
    if dw:
        ev.append("図面の言葉:" + "・".join(sorted(set(w.replace(" ", "") for w in dw))[:6]))
    if dims:
        ev.append(f"寸法らしい文字 {dims}/{len(rows)}")
    if prices:
        ev.append(f"金額の言葉 {len(prices)}")
    # 判定
    if title_kind in ("order_ack", "delivery", "invoice", "order_doc", "supplier_quote"):
        kind, score = title_kind, 0.9
        if drawing_score >= 6 and title_kind == "supplier_quote" and dim_ratio > 0.25:
            kind, score = "drawing_priced", 0.6      # 図面に「御見積」の書き込み
    elif drawing_score >= 5:
        kind, score = ("drawing_priced", 0.7) if len(prices) >= 1 else ("drawing", 0.8)
    elif title_kind:
        kind, score = title_kind, 0.75
    elif dim_ratio > 0.28 and len(rows) >= 40:
        kind, score = ("drawing_priced" if prices else "drawing"), 0.5   # 言葉は読めないが寸法だらけ
        ev.append("題名なし・寸法の数字が多い")
    elif len(prices) >= 3:
        kind, score = "supplier_quote", 0.5          # 題名は読めないが金額表
        ev.append("題名なし・金額表")
    else:
        kind, score = "other", 0.3
    return {"kind": kind, "label": KINDS[kind], "score": score, "evidence": ev, "by": "推定(統括AI page_kind.py)"}
