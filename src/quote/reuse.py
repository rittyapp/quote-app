"""同じ図面の流用(2026-11-20 ユーザー指示)。
同じ図面が別の装置・別の見積番号で同時期に来ることが多いので、前に解析した結果をそのまま使い、解析AIに回さない。

判定(ファイル名・図番だけでは決めない。名前が同じでも中身が違う・名前が違っても中身が同じことがある):
  1. 元PDFのハッシュ(source.sha256)とページ番号が同じ … 中身が1バイトも違わない → 流用
  2. ページ画像(PNG)のハッシュが同じ … 同じページを同じ解像度で絵にした物 → 流用
  3. 見た目がほぼ同じ(まとめたPDFから切り出したページと単体のPDFなど。ファイルは別物) → 流用して「要確認」
     まず小さな縮小画像で候補を絞り、ページ全体を1画素単位で重ねて、線が1か所でも違えば(寸法の数字1つでも)流用しない。
流用する物: 図面から読んだ事実(材質・寸法・穴・加工・精度・人の訂正)。
流用しない物: 数量(注文ごとに違う)・見積番号・分類(今回のフォルダ)。
価格: 元の図面の最後の更新から1か月以内なら、元の単価(人が直した後の単価)をそのまま使う。
      1か月を過ぎていたら、今の単価・補正で計算し直して「要確認」。
同じ取り込みの中で同じ図面が重なった時は1枚だけ解析し、残りは「流用待ち」(解析AIに渡さない)。解析が済んだら流用する。
"""
from __future__ import annotations

import copy
import hashlib
import json
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from . import store
from .paths import CACHE

SIG_FILE = CACHE / "reuse_sig.json"
PRICE_DAYS = 30
SIG_N = 32                       # 縮小画像 32×32(候補を絞る用)
SIG_MAX_DIFF = 14.0              # 縮小画像の平均の差がこれ以下なら候補(同じ図面の別PDF ≈ 3、別の図面 ≈ 6〜)
FINE_TOTAL = 400                 # ページ全体で重ならない線の画素数(同じ図面 ≈ 60 以下、別の図面 ≈ 数万)
FINE_BLOCK = 25                  # 32×32 画素の1マスで重ならない画素数(数字1つ違うとこれを超える)
_LOCK = threading.Lock()

FACT_COPY = ("page_kind", "quote_target", "skip_reason", "material", "surface", "heat_treatment", "dimensions",
             "features", "process_main", "precision_class", "purchased", "document", "fact_edits", "material_candidates", "sourcing", "materials", "materials_by")
PRICE_COPY = ("material_quote_web", "material_quotes", "material_quote_result", "material_pick")
NO_HEADER = ("quantity", "quantity_source")


# ---------------------------------------------------------------- 画像の指紋
def _png_info(png: Path) -> Optional[dict]:
    try:
        b = png.read_bytes()
    except OSError:
        return None
    try:
        import io
        from PIL import Image
        with Image.open(io.BytesIO(b)) as im:
            w, h = im.size
            g = im.convert("L").resize((SIG_N, SIG_N))
            sig = bytes(g.getdata()).hex()
    except Exception:  # noqa: BLE001
        return None
    return {"sha": hashlib.sha256(b).hexdigest(), "sig": sig, "w": w, "h": h}


def _load_sigs() -> dict:
    try:
        return json.loads(SIG_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_sigs(d: dict) -> None:
    try:
        CACHE.mkdir(parents=True, exist_ok=True)
        tmp = SIG_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        tmp.replace(SIG_FILE)
    except OSError as ex:
        print(f"流用の指紋を保存できませんでした: {ex}")


def _sig_of(json_path: Path, sigs: dict, budget: list) -> Optional[dict]:
    """そのページの画像の指紋(キャッシュ。画像が変わっていたら作り直す)。budget[0] = 新しく作ってよい残り数"""
    png = json_path.with_suffix(".png")
    try:
        mt = png.stat().st_mtime
    except OSError:
        return None
    k = json_path.stem
    c = sigs.get(k)
    if c and c.get("mt") == mt:
        return c
    if budget[0] <= 0:
        return None
    budget[0] -= 1
    info = _png_info(png)
    if not info:
        return None
    info["mt"] = mt
    sigs[k] = info
    return info


def _coarse(a: dict, b: dict) -> float:
    if abs(a["w"] / a["h"] - b["w"] / b["h"]) > 0.02:
        return 999.0
    x, y = bytes.fromhex(a["sig"]), bytes.fromhex(b["sig"])
    return sum(abs(p - q) for p, q in zip(x, y)) / len(x)


def _fine_same(png_a: Path, png_b: Path) -> bool:
    """ページ全体を1画素単位で重ねる(ずれは ±3 画素まで探す)。線が1か所でも違えば False"""
    try:
        import numpy as np
        from PIL import Image, ImageFilter
        with Image.open(png_a) as A0, Image.open(png_b) as B0:
            A = A0.convert("L")
            B = B0.convert("L")
            if B.size != A.size:
                B = B.resize(A.size)
            a = np.asarray(A) < 160
            b = np.asarray(B) < 160
    except Exception:  # noqa: BLE001
        return False
    best = None
    for dx in range(-3, 4):
        for dy in range(-3, 4):
            bs = np.roll(np.roll(b, dy, 0), dx, 1)
            r = int((a ^ bs).sum())
            if best is None or r < best[0]:
                best = (r, dx, dy)
    bs = np.roll(np.roll(b, best[2], 0), best[1], 1)
    dil = lambda m: np.asarray(Image.fromarray((m * 255).astype("uint8")).filter(ImageFilter.MaxFilter(3))) > 0   # noqa: E731
    miss = (a & ~dil(bs)) | (bs & ~dil(a))
    if int(miss.sum()) > FINE_TOTAL:
        return False
    n = 32
    H, W = miss.shape
    blk = miss[: H // n * n, : W // n * n].reshape(H // n, n, W // n, n).sum(axis=(1, 3))
    return int(blk.max()) <= FINE_BLOCK


# ---------------------------------------------------------------- 流用元の一覧
def _analyzed(rec: dict) -> bool:
    st = (rec.get("extraction") or {}).get("status")
    return st not in (None, "TODO") and not (rec.get("extraction") or {}).get("reuse_wait")


def _when(rec: dict, path: Path) -> str:
    try:
        return store.updated_at(rec, path)[0] or ""
    except Exception:  # noqa: BLE001
        return (rec.get("extraction") or {}).get("at") or ""


def _sources() -> list:
    """解析済み(【3】と【2】の解析済み)のページ [(path, rec)]。新しい順"""
    out = [(p, r) for p, r in store.load_many(store.iter_json("all"), cached=True) if _analyzed(r)]
    from . import archive
    for i, e in archive._index().items():              # 過去ログの図面からも流用する(前は、過去ログの図面をまた入れると解析し直していた。2026-12-25)
        p = archive.path_of(i) if _analyzed(e["rec"]) else None
        if p:
            out.append((p, e["rec"]))
    out.sort(key=lambda x: _when(x[1], x[0]), reverse=True)
    return out


def _match(p: Path, rec: dict, sources: list, sigs: dict, budget: list):
    """(流用元 path, rec, 段 1/2/3) か None"""
    src = rec.get("source") or {}
    sha, pg = src.get("sha256"), src.get("page")
    for q, r in sources:                                  # 1. 元PDFが同じ
        s2 = r.get("source") or {}
        if sha and s2.get("sha256") == sha and s2.get("page") == pg and q != p:
            return q, r, 1
    me = _sig_of(p, sigs, [10 ** 6])
    if not me:
        return None
    cands = []
    for q, r in sources:
        if q == p:
            continue
        o = _sig_of(q, sigs, budget)
        if not o:
            continue
        if o["sha"] == me["sha"]:                         # 2. ページ画像が同じ
            return q, r, 2
        d = _coarse(me, o)
        if d <= SIG_MAX_DIFF:
            cands.append((d, q, r))
    for _d, q, r in sorted(cands, key=lambda x: x[0])[:5]:   # 3. 見た目がほぼ同じ(1画素単位で確かめる)
        if _fine_same(p.with_suffix(".png"), q.with_suffix(".png")):
            return q, r, 3
    return None


# ---------------------------------------------------------------- 流用する
def _copy(dst: dict, src: dict, src_path: Path, tier: int) -> None:
    now = datetime.now()
    for k in FACT_COPY:
        if k in src:
            dst[k] = copy.deepcopy(src[k])
    h = copy.deepcopy(src.get("header") or {})
    for k in NO_HEADER:
        h[k] = (dst.get("header") or {}).get(k)
    dst["header"] = h
    when = _when(src, src_path)
    try:
        fresh = datetime.fromisoformat(when[:19]) >= now - timedelta(days=PRICE_DAYS)
    except ValueError:
        fresh = False
    q = dst.setdefault("quality", {})
    rr = [x for x in (src.get("quality") or {}).get("review_reasons") or [] if "流用" not in str(x) and "数量" not in str(x)]
    if not h.get("quantity"):
        rr.append("数量は今回の注文書・部品リストで確認(流用しない)")
    unit = (src.get("estimate") or {}).get("unit_price")
    if fresh:
        dst["adjust"] = {**copy.deepcopy(src.get("adjust") or {}), "selected": False}
        from . import price_lock
        price_lock.unlock(dst)                     # ロックは見積書を出した図面だけの物。新しい図面には引き継がない
        for k in PRICE_COPY:
            if k in src:
                dst[k] = copy.deepcopy(src[k])
        if unit is not None:
            dst["adjust"]["override_unit_price"] = unit
            dst["adjust"]["note"] = f"前回と同じ図面({src.get('id')} {when[:10]})の単価 {unit:,} 円を流用"
    else:
        rr.append(f"流用元の見積から1か月を過ぎたので、今の単価・補正で計算し直した(前回 {when[:10]} {unit if unit is not None else '-'} 円。要確認)")
    if tier == 3:
        rr.append(f"見た目がほぼ同じ図面({src.get('id')})から流用(ファイルは別物。要確認)")
    q["review_reasons"] = rr
    ext = dst.setdefault("extraction", {})
    se = src.get("extraction") or {}
    ext.update(status="DONE", at=now.isoformat(timespec="seconds"), by="流用",
               evidence=copy.deepcopy(se.get("evidence") or {}), notes=list(se.get("notes") or []))
    ext.pop("reuse_wait", None)
    ext.pop("priority", None)
    # 重複(2026-12-11 ユーザー指示): 同じPDF(ハッシュが同じ)・同じ分類・同じ日に入った物は「流用」ではなく「重複」。分類が違えば流用
    dup = tier == 1 and _cat(dst) == _cat(src) and when[:10] == now.strftime("%Y-%m-%d")
    dst["reuse"] = {"from": src.get("id"), "from_folder": src_path.parent.name, "from_at": when, "tier": tier,
                    "kind": "重複(同じPDF・同じ分類・同じ日)" if dup else {1: "同じPDF", 2: "同じページ画像", 3: "見た目がほぼ同じ(要確認)"}[tier],
                    "dup": dup, "price": "前回の単価" if fresh and unit is not None else "計算し直し", "at": now.isoformat(timespec="seconds")}


def _lost_qty(rec: dict) -> Optional[int]:
    """自分自身との「重複」で消えた数量(図面から読んだ根拠に残っている数)。無ければ None"""
    import re
    u, e = rec.get("reuse") or {}, rec.get("extraction") or {}
    if e.get("by") != "流用" or (u and u.get("from") != rec.get("id")) or (rec.get("header") or {}).get("quantity"):
        return None
    m = re.search(r"[『「]\s*(\d{1,5})\s*[』」]", str((e.get("evidence") or {}).get("quantity") or ""))
    return int(m[1]) if m and int(m[1]) else None


def broken(rec: dict) -> bool:
    """自分自身との「重複」で壊れた図面か(2026-12-24 の不具合。見回りが直す)"""
    u = rec.get("reuse") or {}
    return bool(u.get("from") and u.get("from") == rec.get("id")) or _lost_qty(rec) is not None


def _put_qty(rec: dict) -> bool:
    q = _lost_qty(rec)
    if q is None:
        return False
    h = rec.setdefault("header", {})
    h["quantity"], h["quantity_source"] = q, str(rec["extraction"]["evidence"]["quantity"])
    qu = rec.get("quality") or {}
    if qu.get("review_reasons"):
        qu["review_reasons"] = [x for x in qu["review_reasons"] if "数量は今回の注文書" not in str(x)]
    print(f"消えていた数量を戻しました: {rec.get('id')} {q}個({h['quantity_source']})")
    return True


def release_price(rec: dict) -> bool:
    """流用で入れた「前回の単価」を、その後に解析し直した図面から外す(2026-12-24)。
    外さないと、材料や加工が変わっても前の単価のままになり、原価を割る。人が決めた単価(値かメモを変えた・決定した)は残す"""
    u, a, e = rec.get("reuse") or {}, rec.get("adjust") or {}, rec.get("extraction") or {}
    v = a.get("override_unit_price")
    qty = _put_qty(rec)
    if u.get("from") and u.get("from") == rec.get("id"):         # 自分自身との「重複」(2つ目に送られた同じ物を、後から取り込んだ不具合。2026-12-24)
        if str(a.get("note") or "").startswith("前回と同じ図面(") and not a.get("decided") and not a.get("unit_lock"):
            a["override_unit_price"], a["note"] = None, ""
        rec["reuse"] = None
        print(f"間違って付いた「重複」の印を外しました: {rec.get('id')}")
        return True
    if u.get("price") != "前回の単価" or v is None or a.get("decided") or a.get("unit_lock"):
        return qty
    try:
        auto = str(a.get("note") or "") .startswith("前回と同じ図面(") and f"単価 {v:,} 円を流用" in str(a["note"])
    except (TypeError, ValueError):
        return False
    if not auto or e.get("status") != "DONE" or e.get("by") == "流用" or str(e.get("at") or "") <= str(u.get("at") or ""):
        return False
    a["override_unit_price"] = None
    a["note"] = ""
    u["price"] = "計算し直し(解析し直したため)"
    print(f"流用した単価を外しました(解析し直したので、今の内容で計算します): {rec.get('id')} 前の単価 {v:,} 円")
    return True


def _cat(rec: dict) -> str:
    """一覧の「分類」(取り込んだサブフォルダ名)"""
    c = rec.get("category") if rec.get("category") is not None else (rec.get("provenance") or {}).get("case_folder")
    return str(c or "")


def _can_reuse(rec: dict) -> bool:
    """まだ誰も読んでいない TODO だけ(人の値・再解析の頼みがある物は流用しない)"""
    ext = rec.get("extraction") or {}
    return ext.get("status") == "TODO" and not ext.get("reanalyze") and not rec.get("fact_edits") and not rec.get("reuse")


def apply(paths=None, est=None) -> dict:
    """paths(新しく取り込んだページの JSON。None なら【2】の TODO 全部)に流用できる物があれば流用する"""
    with _LOCK:
        if paths is None:
            paths = [p for p, r in store.load_many(store.iter_json("work"), cached=True) if _can_reuse(r) or (r.get("extraction") or {}).get("reuse_wait")]
        paths = [Path(p) for p in paths]
        if not paths:
            return {"reused": [], "wait": []}
        sigs = _load_sigs()
        budget = [300]                                    # 1回に新しく指紋を作る数(初回はNASの画像を読むので少しずつ)
        sources = _sources()
        if est is None:
            from .estimate import Estimator
            est = Estimator()
        reused, wait, leaders = [], [], {}
        items = []
        for p in paths:
            try:
                rec = store.load(p)
            except Exception:  # noqa: BLE001
                continue
            ext = rec.get("extraction") or {}
            if _can_reuse(rec) or ext.get("reuse_wait"):
                items.append((p, rec))
        items.sort(key=lambda x: (bool((x[1].get("extraction") or {}).get("reuse_wait")), str(x[0])))   # 待っていない方を先(解析する1枚に選ぶ)
        for p, rec in items:
            ext = rec.get("extraction") or {}
            m = _match(p, rec, sources, sigs, budget)
            if m:
                q, src, tier = m
                if store.ARCHIVE in q.parents:         # 索引は簡易版なので、元の図面を読む
                    src = store.load(q)
                    if src.get("skip_reason") and str(src["skip_reason"]).startswith("ユーザーがSKIP"):
                        src = {**src, "quote_target": True, "skip_reason": None}
                _copy(rec, src, q, tier)
                try:
                    rec = est.apply(rec)
                except Exception as ex:  # noqa: BLE001
                    print(f"流用した {p.stem} の計算ができませんでした: {ex}")
                store.save(p, rec)
                store.mark_seen([p.stem])
                reused.append((p.stem, src.get("id"), tier))
                print(f"同じ図面を流用: {p.stem} ← {src.get('id')}({rec['reuse']['kind']}・{rec['reuse']['price']})。解析AIには回しません")
                continue
            me = _sig_of(p, sigs, [10 ** 6])               # 同じ取り込みの中で同じ図面が重なった → 1枚だけ解析、残りは待つ
            key = me["sha"] if me else None
            if key and key in leaders:
                if ext.get("reuse_wait") != leaders[key]:
                    rec.setdefault("extraction", {})["reuse_wait"] = leaders[key]
                    store.save(p, rec)
                wait.append(p.stem)
                continue
            if key:
                leaders[key] = p.stem
            if ext.get("reuse_wait"):                      # 自分が解析する1枚になった(待っていた相手が消えた等) → 普通に解析へ
                rec["extraction"].pop("reuse_wait", None)
                store.save(p, rec)
        _save_sigs(sigs)
        return {"reused": reused, "wait": wait}


def warm(n: int = 200) -> int:
    """解析済みページの指紋を少しずつ作っておく(アプリの裏で。初回に取り込みが遅くならないように)"""
    with _LOCK:
        sigs = _load_sigs()
        budget = [n]
        for p, _r in _sources():
            if budget[0] <= 0:
                break
            _sig_of(p, sigs, budget)
        _save_sigs(sigs)
        return n - budget[0]
