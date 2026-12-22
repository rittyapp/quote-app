"""材料屋の見積(回答)の取り込み(ユーザー指示 2026-10-29)

流れ:
  1) 一覧の「材料見積」で 【4】材料見積もり\\見積もり準備 に材料屋のフォーマットの CSV を作る(material_quote.export)
  2) 人がそれを白銅などに出して、回答(単価・Web見積番号・荷渡日 入り)の CSV を 【4】材料見積もり\\見積もり確定 に置く
  3) アプリが30秒ごとの見回りで見つけて、1行ずつ図面に結び付ける(このファイル)
     - 図番(備考の頭) + 寸法 + 員数 で照らし合わせる(同じ図番で寸法違いの別ページがあるため、図番だけでは決めない)
     - 商品コードは頭3桁が合えばよい(白銅が 117000 → 117120 のように自動で変えて返すことがある)
  4) 合った図面に material_quote_result を書き、材料費をその単価に置き換えて計算し直す(補正なし。estimate.material_quote_price)
     人が材料費を直接入れている図面(adjust.material_yen)は人の値が優先
  取り込んだファイルは .cache/matq_imported.json に記録(同じファイルは2回取り込まない。中身が変われば取り込み直す)
"""
from __future__ import annotations

import csv
import io
import json
import re
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Optional

from .paths import CACHE, MATQ_DONE

DONE_LOG = CACHE / "matq_imported.json"


def _n(s) -> str:
    return re.sub(r"[\s\-_‐－ー]", "", unicodedata.normalize("NFKC", str(s or "")).upper())


def _size(s) -> str:
    """'10X100X100' / '10×100×100' / '10x100.0x100' → '10x100x100'"""
    t = unicodedata.normalize("NFKC", str(s or "")).lower().replace("×", "x").replace("*", "x")
    parts = []
    for p in t.split("x"):
        p = p.strip()
        try:
            v = float(p)
            parts.append(str(int(v)) if v.is_integer() else str(v))
        except ValueError:
            parts.append(p)
    return "x".join(parts)


def _num(s) -> Optional[float]:
    t = unicodedata.normalize("NFKC", str(s or "")).replace(",", "").strip()
    try:
        return float(t) if t else None
    except ValueError:
        return None


def _read_rows(path: Path) -> list[dict]:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp932"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("文字コードが分かりません")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        return []
    head = [h.replace("※", "").strip() for h in rows[0]]

    def col(*names):
        for nm in names:
            for i, h in enumerate(head):
                if h == nm:
                    return i
        for nm in names:
            for i, h in enumerate(head):
                if nm in h:
                    return i
        return None
    ix = {k: col(*v) for k, v in {
        "code": ("商品",), "process": ("加工方法",), "size": ("寸法",), "qty": ("員数",), "note": ("備考",),
        "web_no": ("Web見積番号",), "unit_price": ("単価",), "unit_kind": ("単価単位",), "unit_name": ("単価呼称単位",),
        "total": ("総額",), "delivery": ("荷渡日",), "factory": ("出荷工場",)}.items()}
    if ix["unit_price"] is not None and ix["unit_kind"] == ix["unit_price"]:
        ix["unit_kind"] = None
    out = []
    for r in rows[1:]:
        if not any(x.strip() for x in r):
            continue
        g = lambda k: (r[ix[k]].strip() if ix.get(k) is not None and ix[k] < len(r) else "")  # noqa: E731
        out.append({k: g(k) for k in ix})
    return out


def _load_log() -> dict:
    try:
        return json.loads(DONE_LOG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_log(d: dict) -> None:
    try:
        DONE_LOG.parent.mkdir(parents=True, exist_ok=True)
        DONE_LOG.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def import_confirmed(est=None, supplier: str = "hakudo", force: bool = False) -> dict:
    """見積もり確定 の新しい(変わった) CSV を取り込む。戻り値 {files: [{name, rows, matched, unmatched}]}"""
    from . import store
    from .material_quote import choice
    if not MATQ_DONE.exists():
        return {"files": []}
    log = _load_log()
    todo = []
    for p in sorted(MATQ_DONE.glob("*.csv")):
        st = p.stat()
        sig = f"{st.st_mtime_ns}_{st.st_size}"
        if force or (log.get(p.name) or {}).get("sig") != sig:
            todo.append((p, sig))
    if not todo:
        return {"files": []}
    # 図面の一覧(【2】と【3】)。材料屋に頼む1行(人の値 > AIの1番目)を作っておく
    from .material_quote import config
    eq = (config().get(supplier) or {}).get("export_qty")   # 材料見積準備で決まった員数(白銅10)で出した行は、図面の員数に関係なく合わせる(2026-10-30)
    index = []
    for path, rec in store.load_many(store.iter_json("all"), cached=True):
        ch = choice(rec, supplier)
        if ch.get("status") != "ok":
            continue
        dn = _n((rec.get("header") or {}).get("drawing_no"))
        if not dn:
            continue
        index.append({"path": path, "id": rec.get("id") or path.stem, "dn": dn, "size": _size(ch.get("size")),
                      "qty": ch.get("qty"), "code": str(ch.get("code") or ""), "sent": bool(rec.get("material_quotes"))})
    out = []
    for p, sig in todo:
        try:
            rows = _read_rows(p)
        except Exception as ex:  # noqa: BLE001
            out.append({"name": p.name, "error": str(ex)})
            continue
        matched, unmatched, writes = [], [], {}
        for i, r in enumerate(rows, start=1):
            if _num(r.get("unit_price")) is None and _num(r.get("total")) is None:
                unmatched.append({"row": i, "note": r.get("note"), "size": r.get("size"), "why": "単価が空(見積できなかった行)"})
                continue
            note, size, qty, code = _n(r.get("note")), _size(r.get("size")), _num(r.get("qty")), str(r.get("code") or "")
            hits = [x for x in index if note.startswith(x["dn"]) and x["size"] == size
                    and (x["qty"] in (None, "") or qty is None or float(x["qty"]) == qty or (eq and float(eq) == qty))
                    and (not code or not x["code"] or code[:3] == x["code"][:3])]
            if len(hits) > 1:                          # 同じ図番・同じ寸法・同じ員数が複数: 材料見積に出した図面を優先、それでも複数なら全部(同じ材料)
                sent = [x for x in hits if x["sent"]]
                hits = sent or hits
            if not hits:
                unmatched.append({"row": i, "note": r.get("note"), "size": r.get("size"), "qty": r.get("qty"),
                                  "why": "合う図面が見つからない(図番・寸法・員数を確認)"})
                continue
            res = {"unit_price": _num(r.get("unit_price")), "unit_kind": r.get("unit_kind") or "", "unit_name": r.get("unit_name") or "",
                   "total": _num(r.get("total")), "qty": qty, "web_no": r.get("web_no") or "", "delivery": r.get("delivery") or "",
                   "code": code, "process_code": r.get("process") or "", "size": r.get("size") or "", "factory": r.get("factory") or "",
                   "file": p.name, "row": i, "at": datetime.now().isoformat(timespec="seconds")}
            for x in hits:
                writes[x["id"]] = (x["path"], res)
                matched.append({"row": i, "id": x["id"], "price": res["unit_price"], "web_no": res["web_no"]})
        for rid, (path, res) in writes.items():
            q = store.find(rid) or path
            try:
                rec = store.load(q)
                mqr = rec.setdefault("material_quote_result", {})
                if mqr.get(supplier):
                    rec.setdefault("material_quote_history", []).append({**mqr[supplier], "replaced_at": res["at"]})
                    rec["material_quote_history"] = rec["material_quote_history"][-10:]
                mqr[supplier] = res
                store.save(q, est.apply(rec) if est else rec)
            except Exception as ex:  # noqa: BLE001
                unmatched.append({"id": rid, "why": f"図面に書けませんでした: {ex}"})
        log[p.name] = {"sig": sig, "at": datetime.now().isoformat(timespec="seconds"), "rows": len(rows),
                       "matched": len({m["id"] for m in matched}), "unmatched": unmatched}
        out.append({"name": p.name, "rows": len(rows), "matched": len({m["id"] for m in matched}), "unmatched": unmatched})
    _save_log(log)
    return {"files": out}


def status() -> dict:
    """取り込みの記録(画面用)"""
    return _load_log()


def clear_all(est=None) -> dict:
    """見積もり確定 を空にする(2026-10-30 ユーザー指示「見積もり確定から全て削除」。入れ直すため)
    - 見積もり確定 のファイルは 【4】材料見積もり\\見積もり確定_削除済み\\日時 へ移す(消さずに残す。不要なら人が消す)
    - 図面に取り込んだ回答(material_quote_result・material_quote_history)を全部外して計算し直す
    - 取り込みの記録(.cache/matq_imported.json)を消す(同じファイルを入れ直したら、また取り込む)"""
    import shutil
    from . import store
    moved = []
    if MATQ_DONE.exists():
        files = [p for p in MATQ_DONE.iterdir() if p.is_file()]
        if files:
            dst = MATQ_DONE.parent / "見積もり確定_削除済み" / datetime.now().strftime("%Y%m%d_%H%M%S")
            dst.mkdir(parents=True, exist_ok=True)
            for p in files:
                shutil.move(str(p), str(dst / p.name))
                moved.append(p.name)
    try:
        DONE_LOG.unlink()
    except OSError:
        pass
    n = 0
    for path, rec in store.load_many(store.iter_json("all"), cached=True):
        if rec.get("material_quote_result") or rec.get("material_quote_history"):
            rec = store.load(path)                  # 保存するので正本から
            rec.pop("material_quote_result", None)
            rec.pop("material_quote_history", None)
            store.save(path, est.apply(rec) if est else rec)
            n += 1
    return {"moved": moved, "records": n}
