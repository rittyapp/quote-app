"""仕入れ見積もり(【5】)の読み取りデータに、ユーザーの書き直しを重ねる。AI値とユーザー値を両方持つ。

ユーザー 2026-10-22: 「読み取ったデータが間違っているので書き直したい。AI値・ユーザー値で両方持てるか。WEBから」
  - AI値 = 読み取り・入力AIが作る market/records.jsonl・pages.jsonl(この仕組みでは書き換えない)
  - ユーザー値 = 見積アプリの「仕入れ見積もり」画面で直した値 → db/supplier_quote_edits.jsonl に1件1行で足していく
  - 使う値(画面・材料屋DB・類似) = ユーザー値があればユーザー値、無ければAI値
  - 書き直しの行は消さない(足すだけ。同じ項目は新しい行が有効)。AI値は edit の "ai" に控えておく

1行の形:
  {"at": "2026-10-22T10:00:00", "by": "user", "target": "record", "file": "x.pdf", "page": 1, "n": 0,
   "fields": {"unit_price": 2600, "grade": "S50C"}, "ai": {"unit_price": 260, "grade": null}, "note": "単価の桁違い"}
  target: "page"(ページの種類・取引先・日付・書類番号) / "record"(明細の1行。n=ページ内の順番) /
          "add"(AIが取りこぼした行を足す。n="u1" 等) / "delete"(この行は間違い・除外。消さずに印だけ)
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional

from .paths import DB, MARKET

EDITS = DB / "supplier_quote_edits.jsonl"

PAGE_FIELDS = {"page_kind": "ページの種類", "supplier_name": "取引先", "doc_date": "日付", "doc_no": "書類番号", "note": "メモ"}
RECORD_FIELDS = {"name": "品名", "drawing_no": "図番", "material_raw": "材質(書類の表記)", "grade": "材質(正規値)",
                 "size_text": "寸法(書類の表記)", "sizes_mm": "寸法(3辺mm)", "qty": "数量", "per": "単位", "unit_price": "単価",
                 "amount": "金額", "process_raw": "加工・内容", "scope_word": "価格の範囲", "note": "メモ"}
NUM = {"qty", "unit_price", "amount"}


def load_edits(path: Path = EDITS) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8-sig").splitlines() if l.strip()]


def _parse(field: str, v):
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if field in NUM:
        f = float(str(v).replace(",", "").replace("¥", "").replace("円", ""))
        return int(f) if f.is_integer() else f
    if field == "sizes_mm":
        import re
        nums = [float(x) for x in re.split(r"[\s×xX*,、]+", str(v).strip()) if x] if not isinstance(v, list) else [float(x) for x in v]
        if len(nums) not in (0, 3):
            raise ValueError("寸法は3つ(例: 15 × 130 × 240)")
        return sorted(int(x) if x.is_integer() else x for x in nums)
    return str(v).strip()


def add_edit(target: str, file: str, page: int, fields: Optional[dict] = None, n=None, ai: Optional[dict] = None,
             note: Optional[str] = None, by: str = "user", path: Path = EDITS) -> dict:
    """書き直しを1行足す(足すだけ)。値が AI値と同じ項目は「ユーザー値なし(=AI値に戻す)」として None を記録。"""
    if target not in ("page", "record", "add", "delete", "undelete"):
        raise ValueError(f"target が不正: {target}")
    allowed = PAGE_FIELDS if target == "page" else RECORD_FIELDS
    clean = {}
    for k, v in (fields or {}).items():
        if k not in allowed:
            raise ValueError(f"直せない項目: {k}")
        clean[k] = _parse(k, v)
    if target == "page" and clean.get("page_kind"):
        from .page_kind import KINDS
        if clean["page_kind"] not in KINDS:
            raise ValueError(f"ページの種類が不正: {clean['page_kind']}")
    row = {"at": datetime.now().isoformat(timespec="seconds"), "by": by, "target": target, "file": file, "page": int(page),
           "n": n, "fields": clean, "ai": ai or {}, "note": note}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def merge_page(file: str, page: int, ai_records: list[dict], ai_page: dict, edits: Iterable[dict]) -> dict:
    """1ページ分: AI値とユーザー値を重ねた結果。各値に _ai(元のAI値)と _user(ユーザーが直した項目)を付ける。"""
    eds = [e for e in edits if e.get("file") == file and int(e.get("page") or 1) == int(page)]
    pg_user: dict = {}
    for e in eds:
        if e["target"] == "page":
            for k, v in e["fields"].items():
                pg_user[k] = (v, e["at"], e.get("note"))
    page_out = {**ai_page, "_ai": dict(ai_page), "_user": {k: {"value": v, "at": at, "note": nt} for k, (v, at, nt) in pg_user.items() if v is not None}}
    for k, meta in page_out["_user"].items():
        page_out[k] = meta["value"]
    recs = [{**r, "_n": i, "_src": "ai"} for i, r in enumerate(ai_records)]
    for e in eds:
        if e["target"] == "add" and not any(r.get("_n") == e["n"] for r in recs):
            recs.append({"_n": e["n"], "_src": "user", "source_file": file, "page": page})
    out = []
    for r in recs:
        user: dict = {}
        deleted = False
        for e in eds:
            if e.get("n") != r["_n"]:
                continue
            if e["target"] in ("record", "add"):
                for k, v in e["fields"].items():
                    user[k] = {"value": v, "at": e["at"], "note": e.get("note")}
            elif e["target"] == "delete":
                deleted = True
            elif e["target"] == "undelete":
                deleted = False
        ai = {k: r.get(k) for k in RECORD_FIELDS if k in r}
        eff = dict(r)
        for k, m in user.items():
            if m["value"] is None and r["_src"] == "ai":
                continue                              # None = AI値に戻す
            eff[k] = m["value"]
        eff["_ai"] = ai
        eff["_user"] = {k: m for k, m in user.items() if not (m["value"] is None and r["_src"] == "ai")}
        eff["_deleted"] = deleted
        out.append(eff)
    return {"page": page_out, "records": out}


def user_records(edits: Optional[list[dict]] = None) -> dict:
    """(file, page) → 書き直しのある明細の件数。一覧に「人が直した」印を出すため。"""
    c: dict = {}
    for e in edits if edits is not None else load_edits():
        c.setdefault((e.get("file"), int(e.get("page") or 1)), set()).add((e["target"], str(e.get("n"))))
    return {k: len(v) for k, v in c.items()}
