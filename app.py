"""見積アプリ(ローカルWeb)。ダブルクリック or `python app.py` → ブラウザが開く。

    http://localhost:8765
    ・【2】見積もり中 の全JSONを一覧(状態・価格・要確認の理由)
    ・数量 / 図面ごとの補正 / 単価の手入力 / 備考 をその場で編集 → 自動で再計算して JSON に保存
    ・補正値(全体・客先・加工種別・材質)の編集 → config/corrections.yaml に保存して全件再計算
    ・チェックした図面 → 見積書Excel 1ファイル(【4】見積もり)。必要なら図面フォルダを【3】見積もり済みへ移動
    ・一覧は処理日(取り込んだ日時)の新しい順。「読み取り内容を訂正」で図面の事実(図番・材質・寸法…)を直せる(履歴が残る)
    ・「類似図面」で同じ図番・似た図面の見積単価/実績と並べ、この見積が外れていないかを見る
    ・「取り込み」ボタン = 【1】見積もり前 の PDF を【2】へ移してページ分割(事実の読み取りはAIの仕事。docs/AI作業手順.md)

外部ライブラリ: PyYAML, openpyxl, PyMuPDF(取り込み時のみ)。サーバーは標準ライブラリ。データは外部に送らない。
"""
from __future__ import annotations

import json
import re
import os
from typing import Optional
import mimetypes
import sys
import threading
import traceback
import time
from datetime import datetime
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

import yaml  # noqa: E402
if getattr(yaml, "__with_libyaml__", False):     # 設定(yaml)の読み込みを C 版に(図面詳細が開くのが遅い対策。読み込み 約8倍速。2026-11-11)
    yaml.safe_load = lambda stream: yaml.load(stream, Loader=yaml.CSafeLoader)  # noqa: E731

from quote import store  # noqa: E402
from quote import pdf_lock  # noqa: E402
from quote.estimate import Estimator  # noqa: E402
from quote.paths import ARCHIVE, CONFIG, DONE, OUT, WORK  # noqa: E402

PORT = 8765
from quote.paths import BASE, BUY as BUY_PDF, CACHE, MARKET  # noqa: E402  買値の元PDF=【5】仕入れ見積もり(変更しない)
LOCK = threading.Lock()
EDITABLE = {  # 画面から書き換えてよい項目(それ以外は AI/人が JSON を直接直す)
    "qty": ("header", "quantity"), "drawing_factor": ("adjust", "drawing_factor"), "override": ("adjust", "override_unit_price"),
    "remark": ("adjust", "remark"), "note": ("adjust", "note"), "customer": ("header", "customer"),
    "contact": ("header", "contact"),   # 客先の担当者(見積書の宛先。一覧で直接入れる 2026-12-20)
}


def _market_data() -> dict:
    """market/ の sources.csv(OCRしたページ)・records.jsonl(明細)・review.csv(要確認)・inventory.json(全ファイル)を読む。"""
    import csv
    def rd_csv(name):
        p = MARKET / name
        return list(csv.DictReader(p.open(encoding="utf-8-sig"))) if p.exists() else []
    recs = []
    p = MARKET / "records.jsonl"
    if p.exists():
        recs = [json.loads(l) for l in p.read_text(encoding="utf-8-sig").splitlines() if l.strip()]
    inv = json.loads((MARKET / "inventory.json").read_text(encoding="utf-8-sig")) if (MARKET / "inventory.json").exists() else []
    return {"sources": rd_csv("sources.csv"), "records": recs, "review": rd_csv("review.csv"), "inventory": inv}


_OCR_CACHE: dict = {"sig": None, "index": {}}


def _ocr_index() -> dict:
    """(ファイル名, ページ) → {path, kind…}。market/ocr/*.json.gz を読み、ページの種類を推定(変わった時だけ読み直す)。
    読み取りAIの market/pages.jsonl に page_kind があればそちらを優先。"""
    import gzip
    from quote.page_kind import KINDS, classify
    ents = [e for e in os.scandir(MARKET / "ocr") if e.name.endswith(".json.gz")] if (MARKET / "ocr").exists() else []   # 一覧1回で更新時刻も取る
    files = sorted(Path(e.path) for e in ents)
    pj = MARKET / "pages.jsonl"
    sig = (len(files), max((e.stat().st_mtime for e in ents), default=0), pj.stat().st_mtime if pj.exists() else 0)
    if _OCR_CACHE["sig"] == sig:
        return _OCR_CACHE["index"]
    idx: dict = {}
    for f in files:
        try:
            o = json.loads(gzip.open(f, "rt", encoding="utf-8").read())
        except Exception:  # noqa: BLE001
            continue
        c = classify(o)
        idx[(o.get("file"), int(o.get("page") or 1))] = {"ocr": f.name, "kind": c["kind"], "kind_label": c["label"],
                                                         "kind_by": c["by"], "kind_evidence": c["evidence"], "n_lines": len(o.get("rows") or [])}
    if pj.exists():                       # 読み取りAIが書いた種類・抽出状態(新しい形。無い項目は無視)
        for line in pj.read_text(encoding="utf-8-sig").splitlines():
            if not line.strip():
                continue
            p = json.loads(line)
            k = (p.get("file"), int(p.get("page") or 1))
            e = idx.setdefault(k, {})
            if p.get("page_kind"):
                e.update(kind=p["page_kind"], kind_label=KINDS.get(p["page_kind"], p["page_kind"]),
                         kind_by=p.get("kind_by") or "読み取りAI", kind_evidence=p.get("kind_evidence") or [])
            e["extract_status"] = p.get("status")
    _OCR_CACHE.update(sig=sig, index=idx)
    return idx


def _market_pages(scope: str = "ocr") -> list[dict]:
    d = _market_data()
    oidx = _ocr_index()
    by_page: dict = {}
    for r in d["records"]:
        by_page.setdefault((r.get("source_file"), int(r.get("page") or 1)), []).append(r)
    review = {(r.get("source_file"), int(r.get("page") or 1)) for r in d["review"]}
    inv = {x.get("file"): x for x in d["inventory"]}
    if scope == "all":
        base = [{"file": x.get("file"), "page": 1, "pages": x.get("pages"), "date": x.get("date"),
                 "supplier_key": x.get("supplier_key"), "supplier_name": x.get("supplier_name"), "group": x.get("group")}
                for x in d["inventory"]]
        seen = {(b["file"], 1) for b in base}
        base += [{"file": f, "page": pg} for (f, pg) in by_page if (f, pg) not in seen]
    else:
        base = [{**s, "page": int(s.get("page") or 1)} for s in d["sources"]]
        seen = {(b["file"], b["page"]) for b in base}
        src_by_file = {s.get("file"): s for s in d["sources"]}
        for (f, pg) in list(by_page) + [k for k, v in oidx.items() if v.get("ocr")]:   # OCRしたページは全部出す
            if (f, pg) not in seen:
                seen.add((f, pg))
                base.append({**{k: v for k, v in (src_by_file.get(f) or {}).items() if k not in ("page",)}, "file": f, "page": pg})
    from quote import supplier_quotes as sq
    from quote.page_kind import KINDS
    eds_by: dict = {}
    for e in sq.load_edits():
        eds_by.setdefault((e.get("file"), int(e.get("page") or 1)), []).append(e)
    out = []
    for b in base:
        key = (b["file"], b["page"])
        rs = by_page.get(key, [])
        meta = inv.get(b["file"], {})
        if key in eds_by:                       # ユーザーの書き直しを重ねる(AI値は _ai に残る)
            m = sq.merge_page(b["file"], b["page"], rs, {}, eds_by[key])
            rs = [r for r in m["records"] if not r["_deleted"]]
            pu = m["page"]["_user"]
        else:
            pu = {}
        first = rs[0] if rs else {}
        out.append({
            "file": b["file"], "page": b["page"], "pages": b.get("pages") or meta.get("pages"),
            "date": b.get("date") or meta.get("date") or first.get("doc_date"),
            "supplier": (b.get("supplier_name") or meta.get("supplier_name") or first.get("supplier_name") or b.get("group") or "").removeprefix("prefix:"),
            "supplier_main": first.get("supplier_main"), "doc_type": first.get("doc_type"), "doc_no": first.get("doc_no"),
            "n": len(rs), "amount": sum((r.get("amount") or 0) for r in rs) or None,
            "materials": sorted({r.get("grade") or r.get("material_raw") for r in rs if r.get("grade") or r.get("material_raw")}),
            "names": [r.get("name") or r.get("drawing_no") or "" for r in rs][:4],
            "review": key in review, "flags": sorted({f for r in rs for f in (r.get("flags") or [])}),
            "kind": (oidx.get(key) or {}).get("kind") or ("supplier_quote" if rs else None),
            "kind_label": (oidx.get(key) or {}).get("kind_label") or ("見積書(仕入先から)" if rs else "未判定(OCRなし)"),
            "kind_by": (oidx.get(key) or {}).get("kind_by"), "has_ocr": bool((oidx.get(key) or {}).get("ocr")),
            "user_edits": len(eds_by.get(key, [])),
            "extract_status": (oidx.get(key) or {}).get("extract_status"),
        })
        o = out[-1]
        if pu.get("page_kind"):
            o.update(kind=pu["page_kind"]["value"], kind_label=KINDS.get(pu["page_kind"]["value"]), kind_by="人(ユーザー)")
        if pu.get("supplier_name"):
            o["supplier"] = pu["supplier_name"]["value"]
        if pu.get("doc_date"):
            o["date"] = pu["doc_date"]["value"]
        if pu.get("doc_no"):
            o["doc_no"] = pu["doc_no"]["value"]
    out.sort(key=lambda r: (r.get("date") or "", r["file"], -r["page"]), reverse=True)
    return out


@pdf_lock.serial
def _page_png(pdf: bytes, page: int, width: int = 0, long_side: int = 0, kind: str = "pdf") -> bytes | None:
    """PDF(か画像)の1ページを PNG に。width = 幅、long_side = 長い辺"""
    import fitz  # PyMuPDF
    doc = fitz.open(stream=pdf, filetype=kind)
    if page > len(doc):
        return None
    pp = doc[page - 1]
    zoom = width / max(pp.rect.width, pp.rect.height) if width else long_side / max(pp.rect.width, pp.rect.height)
    return pp.get_pixmap(matrix=fitz.Matrix(zoom, zoom)).tobytes("png")


def _page_clip(pdf: bytes, r: tuple, long_side: int = 2600, kind: str = "pdf") -> bytes:
    """1ページ目の一部だけを、原本から大きく描く(r = 左・上・右・下の割合 0〜1)。小さい文字用"""
    import fitz  # PyMuPDF
    pp = fitz.open(stream=pdf, filetype=kind)[0]
    b = pp.rect
    clip = fitz.Rect(b.x0 + b.width * r[0], b.y0 + b.height * r[1], b.x0 + b.width * r[2], b.y0 + b.height * r[3])
    zoom = min(long_side / max(clip.width, clip.height), 40)
    return pp.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=clip).tobytes("png")


def _inside(base: Path, rel: str) -> Optional[Path]:
    """base の中のファイルの場所(外へ出る書き方は None)。NAS へ聞かずに文字だけで確かめる"""
    parts = [x for x in re.split(r"[\\/]+", rel) if x not in ("", ".")]
    if not parts or any(x == ".." or ":" in x or "\0" in x for x in parts):
        return None
    return base.joinpath(*parts)


def _market_img(rel: str, width: int) -> tuple[bytes, str] | None:
    """買値PDFのページを画像に(.cache/market/<幅>/ に保存して再利用)。rel = <ファイル名>/<ページ>"""
    name, _, pg = rel.rpartition("/")
    src = (BUY_PDF / name).resolve()
    if BUY_PDF.resolve() not in src.parents or not src.is_file():
        return None
    page = max(int(pg or 1), 1)
    from quote import local_cache as lc
    if lc.on():                                    # NAS の時: サーバー PC の SSD の控え(2026-12-22)
        st = src.stat()
        sig, rel0 = (st.st_mtime_ns, st.st_size), f"{name}/{page}"
        data = lc.get(f"market{width}", rel0, sig)
        if data is None:
            data = _page_png(src.read_bytes(), page, width)
            if data is None:
                return None
            lc.put(f"market{width}", rel0, sig, data)
        return data, "image/png"
    cache = CACHE / "market" / str(width) / f"{name}_p{page}.png"
    if not cache.exists() or cache.stat().st_mtime < src.stat().st_mtime:
        data = _page_png(src.read_bytes(), page, width)
        if data is None:
            return None
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(data)
    return cache.read_bytes(), "image/png"


def _user_tasks() -> list:
    """連絡帳の「## ユーザーにお願い」の行だけ(人がする事。常駐モニターの「知らせ」に出す。2026-12-21 ユーザー指示:
    AIどうしの連携は出さない。人の作業が要る時だけ、何をどうするかを書く)"""
    note = ROOT / "docs" / "連絡帳.md"
    out, on = [], False
    try:
        for line in note.read_text(encoding="utf-8").splitlines():
            if line.startswith("## "):
                on = "ユーザーにお願い" in line
            elif on and line.strip().startswith("- ") and len(out) < 20:
                out.append(line.strip()[2:])
    except OSError:
        pass
    return out

def _progress(with_agent: bool = True) -> dict:
    """フォルダの進捗(ユーザーが見る所)。数えるだけで何も書き換えない。"""
    from collections import Counter
    from quote.paths import BASE, INBOX
    st = Counter()
    for p, r in store.load_many(store.iter_json("work"), cached=True):
        st[((r.get("extraction") or {}).get("status") == "TODO" and "TODO") or (r.get("estimate") or {}).get("status")
           or (r.get("quality") or {}).get("status") or "?"] += 1
    outs = sorted(OUT.glob("*.xlsx"), key=lambda p: p.stat().st_mtime, reverse=True) if OUT.exists() else []
    buy = list(BUY_PDF.glob("*.pdf")) if BUY_PDF.exists() else []
    idx = _ocr_index()
    kinds = Counter(v.get("kind_label") for v in idx.values())
    recs = (MARKET / "records.jsonl")
    n_rec = sum(1 for l in recs.read_text(encoding="utf-8-sig").splitlines() if l.strip()) if recs.exists() else 0
    done = sum(1 for v in idx.values() if v.get("extract_status") == "done")
    note = ROOT / "docs" / "連絡帳.md"
    secs = []
    if note.exists():
        cur = None
        for line in note.read_text(encoding="utf-8").splitlines():
            if line.startswith("## "):
                cur = {"title": line[3:].strip(), "lines": []}
                secs.append(cur)
            elif cur is not None and line.strip() and len(cur["lines"]) < 8:
                cur["lines"].append(line.strip())
    return {"base": str(BASE), "inbox": len(list(INBOX.glob("*.pdf"))) if INBOX.exists() else 0,
            "work": dict(st), "work_pdfs": sum(1 for d in os.scandir(WORK) if d.is_dir()) if WORK.exists() else 0,
            "done": sum(1 for d in os.scandir(DONE) if d.is_dir()) if DONE.exists() else 0,
            "out": [{"name": p.name, "url": "/out/" + urllib.parse.quote(p.name),
                     "at": __import__("datetime").datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="minutes")} for p in outs[:15]],
            "buy_pdfs": len(buy), "ocr_pages": len([v for v in idx.values() if v.get("ocr")]), "records": n_rec,
            "extract_done": done, "kinds": dict(kinds.most_common()), "rule_version": est().rules["rule_version"],
            "notes": secs[-6:][::-1], "agent": __import__("quote.agent_runner", fromlist=["status"]).status() if with_agent else None,
            "servers": __import__("quote.server_info", fromlist=["alive"]).alive()}


ONCE_PATHS = {"/api/ai_adopt", "/api/bulk", "/api/reanalyze", "/api/techs/export", "/api/agent/run", "/api/agent/restart", "/api/agent/stop", "/api/ingest",
              "/api/move_done", "/api/priority", "/api/recalc", "/api/corrections", "/api/material_fit", "/api/pricing/save", "/api/techs/pick", "/api/techs/run", "/api/process_times"}
# テックス入力済みの図面で、人の訂正として数える操作(実績の入力は数えない)。2026-10-29
TECHS_WATCH = {"/api/partial", "/api/material_source", "/api/record", "/api/list_edit", "/api/list_reset", "/api/pricing/save", "/api/facts", "/api/material_pick", "/api/bulk"}


def _techs_changed(path: str, b: dict, body: dict) -> bool:
    """本当に何か変わった時だけ(変更なしの保存では印を変えない)"""
    if path == "/api/facts":
        return bool(body.get("changes"))
    if path == "/api/pricing/save":
        return bool(body.get("changed"))
    if path == "/api/bulk":
        return bool(b.get("patch") or b.get("status"))
    return True
_HW = {"mt": 0.0}


def _hakudo_mod():
    """白銅のWeb見積の部品。ファイルが書き換わったら読み直す(白銅の画面が変わった時に、アプリを止めずに直せるように)"""
    import importlib
    from quote import hakudo_web
    try:
        mt = os.path.getmtime(hakudo_web.__file__)
        if _HW["mt"] and mt != _HW["mt"]:
            hakudo_web = importlib.reload(hakudo_web)
        _HW["mt"] = mt
    except OSError:
        pass
    return hakudo_web


_RECENT: dict = {}
_PROG = {"at": 0.0, "val": None, "busy": False}


def _progress_slow() -> dict:
    d = _progress(with_agent=False)
    _PROG.update(at=time.time(), val=d, busy=False)
    return d


def _progress_cached() -> dict:
    """進捗画面用。フォルダの数え上げ・連絡帳など重い所は前回の結果をすぐ返し、30秒より古ければ裏で数え直す。
    読み取りAIの様子だけは毎回新しく取る(ユーザー指示 2026-10-23「進捗の更新が遅い」)。"""
    from quote import agent_runner
    if _PROG["val"] is None:
        _progress_slow()
    elif time.time() - _PROG["at"] > 30 and not _PROG["busy"]:
        _PROG["busy"] = True
        threading.Thread(target=_progress_slow, daemon=True).start()
    out = dict(_PROG["val"])
    out["counted_at"] = datetime.fromtimestamp(_PROG["at"]).isoformat(timespec="seconds")
    out["agent"] = agent_runner.status()
    return out


_EST: dict = {"sig": None, "val": None, "at": 0.0}
_EST_LOCK = threading.Lock()


def est() -> Estimator:
    """見積の計算。設定(config の yaml)が変わった時だけ読み直す(2026-12-22: 前は呼ぶたびに NAS から8つの yaml を読んでいた)。
    呼んだ所がルールを一時的に変える事があるので、設定の値は毎回写しを渡す"""
    import copy
    with _EST_LOCK:
        sig = []
        for n in store.PRICE_CONFIGS:
            try:
                st = os.stat(CONFIG / n)
                sig.append((n, st.st_mtime_ns, st.st_size))
            except OSError:
                sig.append((n, None, None))
        if _EST["sig"] != sig:
            _EST.update(val=Estimator(), sig=sig)
        base = _EST["val"]
    e = copy.copy(base)
    e.rules, e.corr, e.ptimes = copy.deepcopy(base.rules), copy.deepcopy(base.corr), copy.deepcopy(base.ptimes)
    from quote import stock
    e.stock = stock.current()
    return e


_RV: dict = {"mt": 0, "v": ""}


def _rule_version() -> str:
    """見積ルールの版(画面の右上)。一覧の確認のたびに呼ぶので、更新時刻が変わった時だけ読む"""
    from quote import fresh
    mt = fresh.mtime_ns(CONFIG / "estimate_rules.yaml")
    if _RV["mt"] != mt:
        _RV.update(v=est().rules["rule_version"], mt=mt)
    return _RV["v"]


def _num(v):
    if v in ("", None):
        return None
    f = float(v)
    return int(f) if f.is_integer() else f




def _update_busy():
    """GitHub の自動更新をしてはいけない理由(データが壊れないように)。無ければ None(2026-12-19)"""
    try:
        from quote import agent_runner as _ar
        if _ar.status(lite=True).get("running"):
            return "解析AIが作業中な"
        if _ar.between():                                 # 数枚ずつの作業の合間(2026-12-24)
            return "解析AIが続きを始めるところな"
    except Exception:  # noqa: BLE001
        pass
    if LOCK.locked():
        return "データを書き込み中な"
    last = _RUN.get("last_post") or 0
    if time.time() - last < 5 * 60:
        return "だれかが操作中(最後の操作から5分たっていない)な"
    return None

# 常駐モニター・アカウント設定は、サーバーPC(見積アプリが動いている PC)の画面からだけ(2026-12-19 ユーザー指示)
_ADMIN_GET = {"/api/server/waiting", "/monitor", "/monitor.html", "/accounts", "/accounts.html", "/api/server/status", "/api/server/log",
                    "/api/server/cmdlog", "/api/server/access", "/api/ai/accounts", "/api/ai/order", "/api/ai/names", "/api/server/autostart", "/api/server/netcheck",
                    "/api/auth/admin", "/api/server/perf"}

def _collect_facts():
    """解析AIが "_done" を付けた事実ファイルを取り込む(2分ごとの見回りと、解析AIが終わった直後)"""
    from quote import ai_tools
    with LOCK:
        return ai_tools.collect_done()


class H(BaseHTTPRequestHandler):
    def parse_request(self):
        self._t0 = time.perf_counter()               # 速さの記録: 要求を受け取ってから返し終わるまで(2026-12-21)
        return super().parse_request()

    def handle_one_request(self):
        self._t0 = None
        super().handle_one_request()
        if getattr(self, "_t0", None) is not None:
            try:
                from quote import perf
                perf.note(getattr(self, "command", "") or "", getattr(self, "path", "") or "", time.perf_counter() - self._t0)
            except Exception:  # noqa: BLE001
                pass

    def handle(self):
        """ブラウザ側が先に接続を切った(画面を閉じた・再読み込みした)時の WinError 10054 をターミナルに出さない(害は無い。2026-10-30)"""
        try:
            super().handle()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            pass

    def log_message(self, *a):  # 静かに
        pass

    def _send(self, code: int, body, ctype="application/json; charset=utf-8", gz: bool = False):
        """gz=True: body はもう圧縮してある(一覧の全件。何台が開いても圧縮は1回)"""
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False, default=str).encode("utf-8")
        self._code = code
        if gz and "gzip" not in (self.headers.get("Accept-Encoding") or ""):
            import gzip
            data, gz = gzip.decompress(data), False
        elif not gz and len(data) > 2048 and (ctype.startswith("text/") or "json" in ctype or "javascript" in ctype) \
                and "gzip" in (self.headers.get("Accept-Encoding") or ""):
            import gzip                            # 回線が重い端末向け: 一覧の JSON・画面の HTML を縮めて送る(1/5〜1/10 になる。2026-11-20)
            data, gz = gzip.compress(data, 5), True
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            if gz:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            if getattr(self, "_set_cookie", None):        # 接続の許可: この端末の印(2026-12-21)
                self.send_header("Set-Cookie", self._set_cookie)
            self.end_headers()
            self.wfile.write(data)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass       # ブラウザ側が先に切った(ページの移動・再読み込み・画像の読み込み中止)。害は無いので黙って捨てる

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        b = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
        self._last_body = b                     # 操作ログ用(2026-11-12)
        return b

    def _secret_body(self) -> dict:
        """パスワードなどが入る本文。サーバーPC以外からは、暗号化した物だけ受け取る(2026-12-23)。操作ログには中身を残さない"""
        b = self._body()
        self._last_body = {}
        if self._local():
            return b
        from quote import maint
        return maint.unseal(self._dev or "", urllib.parse.urlparse(self.path).path, b)

    def _ai_mask(self, d: dict, always: bool = False) -> dict:
        """解析AIの様子を返す時、サーバーPC(常駐モニター)以外にはAIの名前を略称で(2026-12-22 ユーザー指示)"""
        from quote import ai_names
        raw = self._local() and not always
        return {**(d if raw else ai_names.deep(d)), "raw": raw}

    def _ai_progress(self) -> dict:
        d = _progress_cached()
        if not self._local():
            from quote import ai_names
            d = {**d, "notes": ai_names.deep(d.get("notes") or [])}
        return {**d, "agent": self._ai_mask(d.get("agent") or {})}

    def _qsheet(self, method: str, u, q: dict, b: dict):
        """見積書出力・フォーマット登録・客先設定のAPI。実体は src/quote/quote_sheet.py"""
        import base64
        from quote import quote_sheet as qs
        P = u.path
        try:
            def rows_of(ids):
                out = []
                for i in ids:
                    p = store.find(i)
                    if p:
                        out.append(store.summary(store.load(p), p))
                return out
            if P.startswith("/api/listx"):                     # 一覧の一括Excel出力とひな形(2026-12-22)
                from quote import list_excel as lx
                xl = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                fl = None
                if P == "/api/listx/forms":
                    return self._send(200, {"forms": lx.forms(), "fields": lx.LABEL, "folder": str(lx.FORMS)})
                if P == "/api/listx/export":
                    r = lx.export(rows_of(b.get("ids") or []), b.get("form"))
                    print(f"一括Excel出力: {r['count']}件 {r['name']}(ひな形: {r['form']})")
                    return self._send(200, {**r, "download": "/api/listx/file?name=" + urllib.parse.quote(r["name"])})
                if P == "/api/listx/upload":
                    return self._send(200, lx.register(b.get("name") or "", b.get("filename") or "", base64.b64decode(b.get("data") or "")))
                if P in ("/api/listx/col", "/api/listx/default", "/api/listx/delete"):
                    {"col": lambda: lx.set_col(b["id"], b.get("col"), b.get("field") or None), "default": lambda: lx.set_default(b.get("id") or ""),
                     "delete": lambda: lx.delete(b["id"])}[P.rsplit("/", 1)[1]]()
                    return self._send(200, {"ok": True, "forms": lx.forms()})
                if P == "/api/listx/standard":
                    fl = ("一覧Excel_ひな形の例.xlsx", lx.standard()[0])
                if P == "/api/listx/file":
                    f = lx.OUT / Path(q.get("name") or "").name
                    fl = (f.name, f.read_bytes()) if f.is_file() else None
                if not fl:
                    return self._send(404, {"error": "ファイルがありません"})
                self.send_response(200)
                self.send_header("Content-Type", xl)
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(fl[0]))
                self.send_header("Content-Length", str(len(fl[1])))
                self.end_headers()
                self.wfile.write(fl[1])
                return
            if method == "GET":
                if P == "/api/qforms":
                    return self._send(200, {"forms": qs.list_forms(), "own_staff": qs.own_staff(), "history": self._qhist(), "out": str(qs.QUOTE_OUT)})
                if P == "/api/qform/preview":
                    d = qs._dir(q["id"])
                    which = q.get("which") or "template"
                    f = next((x for x in d.glob("原本.*")), None) if which == "original" else d / "見積書の型.xlsx"
                    if not f or not f.exists():
                        return self._send(404, {"error": "ファイルがありません"})
                    return self._send(200, {"html": qs.preview_html(f.read_bytes(), qs.load_mapping(q["id"]) if which != "original" else None), "file": f.name})
                if P == "/api/quote/preview":
                    f = qs.QUOTE_OUT / Path(q["name"]).name
                    return self._send(200, {"html": qs.preview_html(f.read_bytes()), "file": f.name})
                if P in ("/api/quote/file", "/api/quote/zip"):
                    names = [Path(n).name for n in (q.get("names") or q.get("name") or "").split("|") if n]
                    fl = [{"name": n, "path": str(qs.QUOTE_OUT / n)} for n in names if (qs.QUOTE_OUT / n).is_file()]
                    if not fl:
                        return self._send(404, {"error": "ファイルがありません"})
                    if P == "/api/quote/zip" or len(fl) > 1:
                        nm, data = qs.make_zip(fl)
                        ct = "application/zip"
                    else:
                        nm, data, ct = fl[0]["name"], Path(fl[0]["path"]).read_bytes(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                    self.send_response(200)
                    self.send_header("Content-Type", ct)
                    self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(nm))
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if P == "/api/customers":
                    from collections import Counter
                    cnt = Counter()
                    for r in _rows_cached("all"):
                        m = qs.find_customer(r.get("customer"))
                        if m:
                            cnt[m] += 1
                    return self._send(200, {"customers": qs.customers_list(cnt), "forms": [{"id": f["id"], "name": f["name"]} for f in qs.list_forms()]})
                if P == "/api/customers/rule":           # 客先の決め方(2026-12-25)
                    from quote import customers
                    return self._send(200, customers.rule_view(_rows_cached("all")))
                if P == "/api/customers/xlsx":
                    data = qs.customers_xlsx(bool(q.get("template")))
                    self.send_response(200)
                    self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                    self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote("客先一覧_ひな形.xlsx" if q.get("template") else f"客先一覧_{datetime.now():%Y%m%d}.xlsx"))
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if P == "/api/customers/csv":
                    data = ("\ufeff" + (qs.csv_template() if q.get("template") else qs.customers_csv())).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/csv; charset=utf-8")
                    self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote("客先一覧_ひな形.csv" if q.get("template") else f"客先一覧_{datetime.now():%Y%m%d}.csv"))
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
            else:
                if P == "/api/qform/upload":
                    r = qs.register(b.get("name") or "", b.get("filename") or "", base64.b64decode(b.get("data") or ""))
                    return self._send(200, r)
                if P == "/api/qform/cell":
                    return self._send(200, qs.edit_cell(b["id"], b["addr"], b.get("remove"), b.get("add")))
                if P == "/api/qform/reanalyze":
                    return self._send(200, qs.reanalyze(b["id"]))
                if P == "/api/qform/delete":
                    qs.delete_form(b["id"])
                    return self._send(200, {"ok": True})
                if P == "/api/qform/default":
                    qs.set_default(b["id"])
                    return self._send(200, {"ok": True})
                if P == "/api/qform/rename":
                    qs.rename_form(b["id"], b.get("name") or "")
                    return self._send(200, {"ok": True})
                if P == "/api/qform/ai_request":
                    return self._send(200, qs.ai_request(b["id"]))
                if P == "/api/qform/own_staff":               # 自社の担当者の一覧(2026-12-21)
                    return self._send(200, qs.own_staff_save(b.get("staffs") or []))
                if P == "/api/qform/company":
                    from quote import company as _co
                    _co.update_text({k: b[k] for k in ("company_name", "address", "tel", "fax", "staff_code") if k in b})
                    return self._send(200, {"company": qs._company()})
                if P == "/api/quote/plan":
                    return self._send(200, qs.plan(rows_of(b.get("ids") or []), b.get("over")))
                if P == "/api/quote/export":
                    rs = rows_of(b.get("ids") or [])
                    res = qs.export(rs, b.get("over"))
                    from quote import price_lock
                    with LOCK:                             # 再計算・ほかの保存と重ならないように
                        ng = price_lock.lock_quoted(est(), res["files"])  # 出した図面は自動でロック(2026-12-22 ユーザー指示)
                    if ng:
                        res["warnings"].append(f"ロックできなかった図面が {len(ng)} 件あります。原価ページの「この図面をロック」を付けてください: " + "・".join(ng[:5]))
                    names = "|".join(f["name"] for f in res["files"])
                    res["download"] = "/api/quote/file?names=" + urllib.parse.quote(names)
                    print(f"見積書を出力しました: {len(res['files'])}通 / " + ", ".join(f["name"] for f in res["files"]))
                    return self._send(200, res)
                if P == "/api/customers/save":
                    return self._send(200, qs.customer_save(b.get("name"), b, b.get("rename_from")))
                if P == "/api/customers/rule":
                    from quote import customers
                    customers.rule_save(b)
                    threading.Thread(target=store.write_analyzed_index, daemon=True).start()      # 新しい決め方を当てはめる(裏で。人が入れた客先は変えない)
                    return self._send(200, {"ok": True})
                if P == "/api/customers/delete":
                    qs.customer_delete(b["name"])
                    return self._send(200, {"ok": True})
                if P == "/api/customers/import_xlsx":
                    return self._send(200, qs.customers_import_xlsx(base64.b64decode(b.get("data") or "")))
                if P == "/api/customers/import":
                    return self._send(200, qs.customers_import(b.get("text") or ""))
            return self._send(404, {"error": "not found"})
        except (ValueError, KeyError) as e:
            return self._send(400, {"error": str(e)})

    def _qhist(self):
        """出力した見積書の履歴。対象だった図面(番号・縮小画像)を付ける。消せない(提出の記録なので)"""
        out = []
        from quote import quote_sheet as qs_mod
        for h in qs_mod.history(50):
            items = []
            for i in h.get("ids") or []:
                try:
                    p = store.find(i)
                    if not p:
                        items.append({"id": i, "no": "", "thumb": None})
                        continue
                    sm = store.summary(store.load(p), p)
                    items.append({"id": i, "no": sm.get("drawing_no") or "", "name": sm.get("part_name") or "",
                                  "thumb": f"{sm.get('scope') or 'work'}/{sm.get('png') or ''}"})
                except Exception:  # noqa: BLE001
                    items.append({"id": i, "no": "", "thumb": None})
            out.append({**h, "items": items})
        return out

    def _clip(self, rel: str, r: str):
        """/clip/<work|done|archive>/<フォルダ>/<ページID>.png?r=左,上,右,下 → 全体表示で囲んだ所だけを原本から描く(2026-12-25)。控えは残さない"""
        scope, _, rest = urllib.parse.unquote(rel).partition("/")
        base = {"work": WORK, "done": DONE, "archive": ARCHIVE}.get(scope)
        try:
            v = tuple(min(max(float(x), 0.0), 1.0) for x in r.split(","))
            ok = len(v) == 4 and v[2] - v[0] > 0.002 and v[3] - v[1] > 0.002
        except ValueError:
            ok = False
        p = _inside(base, rest) if base else None
        if not ok or p is None:
            return self._send(404, {"error": "not found"})
        for b in [base] + ([DONE if base == WORK else WORK] if base in (WORK, DONE) else []):          # 【2】⇔【3】へ移った時は、もう一方
            for suf in (".pdf", ".png"):
                try:
                    return self._send(200, _page_clip((b / p.relative_to(base)).with_suffix(suf).read_bytes(), v, kind=suf[1:]), "image/png")
                except ConnectionError:
                    raise
                except Exception:  # noqa: BLE001  無い・描けない時は次の候補(画面は、もとの画像を拡大したまま)
                    continue
        return self._send(404, {"error": "not found"})

    def _thumb(self, rel: str, size: int = 360, sub: str = "thumbs"):
        """/thumb/<work|done>/<フォルダ>/<ページID>.png → 幅約360pxの縮小画像。元のページPDFから作る(PNGが重いため)。"""
        scope, _, rest = urllib.parse.unquote(rel).partition("/")
        base = {"work": WORK, "done": DONE, "archive": ARCHIVE}.get(scope)
        if base is None:
            return self._send(404, {"error": "not found"})
        from quote import local_cache as lc
        if lc.on():                                # NAS の時: サーバー PC の SSD の控え(2026-12-22)
            p = _inside(base, rest)
            if p is None:
                return self._send(404, {"error": "not found"})
            for b in [base] + ([DONE if base == WORK else WORK] if base in (WORK, DONE) else []):      # 開いている間に【2】⇔【3】へ移った時は、もう一方
                for suf in (".pdf", ".png"):
                    src = (b / p.relative_to(base)).with_suffix(suf)
                    try:
                        st = src.stat()
                    except OSError:
                        continue
                    sig, key = (st.st_mtime_ns, st.st_size), f"{src.parent.name}/{src.stem}"
                    data = lc.get(sub, key, sig)
                    if data is None:               # 前の版が NAS に作った縮小画像があれば、それを使う(作り直さない)
                        old = CACHE / sub / ("work" if b == WORK else "done" if b == DONE else "archive") / src.parent.name / f"{src.stem}.png"
                        try:
                            if old.stat().st_mtime >= st.st_mtime:
                                data = old.read_bytes()
                                lc.put(sub, key, sig, data)
                        except OSError:
                            pass
                    if data is None:
                        raw = src.read_bytes()
                        try:
                            data = _page_png(raw, 1, long_side=size, kind=suf[1:])
                            lc.put(sub, key, sig, data)
                        except Exception:  # noqa: BLE001  縮小できなければ元の PNG
                            if suf == ".pdf":
                                continue
                            data = raw
                    return self._send(200, data, "image/png")
            return self._send(404, {"error": "not found"})
        src_png = (base / rest).resolve()
        if base.resolve() not in src_png.parents:
            return self._send(404, {"error": "not found"})
        if not src_png.with_suffix(".pdf").exists() and not src_png.exists():     # 開いている間に【2】⇔【3】へ移った時は、もう一方を見る
            other = DONE if base != DONE else WORK
            alt = (other / rest).resolve()
            if other.resolve() in alt.parents and (alt.exists() or alt.with_suffix(".pdf").exists()):
                scope, base, src_png = ("done" if other == DONE else "work"), other, alt
        cache = CACHE / sub / scope / rest
        src_pdf = src_png.with_suffix(".pdf")
        src = src_pdf if src_pdf.exists() else src_png
        if not src.exists():
            return self._send(404, {"error": "not found"})
        if not cache.exists() or cache.stat().st_mtime < src.stat().st_mtime:
            try:
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_bytes(_page_png(src.read_bytes(), 1, long_side=size, kind=src.suffix[1:].lower()))
            except Exception:  # noqa: BLE001  縮小できなければ元のPNGを返す
                return self._send(200, src_png.read_bytes(), "image/png") if src_png.exists() else self._send(404, {"error": "no image"})
        return self._send(200, cache.read_bytes(), "image/png")

    def _file(self, base: Path, rel: str):
        from quote import local_cache as lc
        if lc.on() and base in (WORK, DONE, ARCHIVE) and rel.lower().endswith((".png", ".pdf", ".jpg")):
            p = _inside(base, urllib.parse.unquote(rel))
            try:
                st = p.stat() if p else None
            except OSError:
                st = None
            if st is None or not __import__("stat").S_ISREG(st.st_mode):
                return self._send(404, {"error": "not found"})
            sig, key = (st.st_mtime_ns, st.st_size), f"{p.parent.name}/{p.name}"
            data = lc.get("page", key, sig)
            if data is None:
                data = p.read_bytes()
                lc.put("page", key, sig, data)
            return self._send(200, data, mimetypes.guess_type(p.name)[0] or "application/octet-stream")
        p = (base / urllib.parse.unquote(rel)).resolve()
        if base.resolve() not in p.parents or not p.is_file():
            return self._send(404, {"error": "not found"})
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        self._send(200, p.read_bytes(), ctype)

    def do_GET(self):
        from quote import access_log
        access_log.touch(self.client_address[0], self.path)
        if self.path.startswith(("/work/", "/done/", "/hires/", "/clip/", "/thumb/", "/api/facts", "/api/record?")):
            _RUN["last_req"] = time.time()            # 人が図面を見ている(控えの下準備は待つ)
        try:
            u = urllib.parse.urlparse(self.path)
            q = dict(urllib.parse.parse_qsl(u.query))
            if self._gate(u.path, False):                 # 接続の許可(2026-12-21 ユーザー指示)
                return None
            if u.path == "/api/auth/state":               # 許可されていない PC の画面用
                from quote import access_control as _ac
                return self._send(200, dict(_ac.state_for(getattr(self, "_dev", None), self._ip()), pc=access_log.who(self._ip())))
            if u.path == "/api/auth/admin":               # 常駐モニター「接続の許可」(サーバーPCだけ)
                if not self._admin():
                    return self._no_admin()
                from quote import access_control as _ac, maint as _mt
                d = dict(_ac.admin(), ip_states=_ac.ip_states(), maint=_mt.state())
                if not self._local():                      # 打ち間違えた文字は本物に近い事があるので、サーバーPCの画面にだけ出す
                    for x in d["devices"]:
                        x["last_wrong"] = None
                return self._send(200, d)
            if u.path == "/api/maint/offer":              # 秘密の入力を包むための公開鍵(2026-12-23)
                from quote import maint as _mt
                return self._send(200, {"local": True} if self._local() else _mt.offer(self._dev or ""))
            if u.path == "/nacl.js":
                return self._send(200, (ROOT / "app" / "nacl.js").read_bytes(), "text/javascript; charset=utf-8")
            _hh = (self.headers.get("Host") or "").split(":")[0].lower()
            if (_RUN.get("lan") and _RUN.get("host") not in (None, "localhost") and _hh in ("localhost", "127.0.0.1", "[::1]")
                    and not u.path.startswith("/api/") and "text/html" in (self.headers.get("Accept") or "")):
                # 画面を localhost で開いた時は、ほかの PC と同じアドレスに切り替える(アドレスを1つにそろえる。2026-12-19)
                self.send_response(302)
                self.send_header("Location", _RUN["url"] + self.path)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if u.path in ("/", "/index.html"):
                return self._send(200, (ROOT / "app" / "index.html").read_bytes(), "text/html; charset=utf-8")
            if u.path in _ADMIN_GET and not self._admin():   # 常駐モニター・アカウント設定。保守用の鍵を決めてある時は鍵が要る(2026-12-23 ユーザー指示)
                if u.path.startswith("/api/"):
                    return self._no_admin()
                return self._send(403, (ROOT / "app" / "maint.html").read_bytes(), "text/html; charset=utf-8")
            if u.path == "/api/server/autostart":
                from quote import tray
                return self._send(200, {"on": tray.autostart_on()})
            if u.path == "/api/servers/lan":              # LAN で動いている見積サーバー(見積一覧・常駐モニター。2026-12-20)
                from quote import netcheck
                return self._send(200, {"servers": netcheck.discover(force=q.get("force") == "1"), "self": _RUN.get("url"), "local": self._local()})
            if u.path == "/api/server/netcheck":          # ほかの PC からつながらない時の確認(常駐モニター。サーバーPCだけ)
                from quote import netcheck
                return self._send(200, netcheck.check(bool(_RUN.get("lan")), str(_RUN.get("url") or "")))
            if u.path == "/api/agent/history":          # 解析AIの作業の履歴(開始・終了・解析した枚数。常駐モニター。2026-11-25)
                from quote import agent_runner
                qd = urllib.parse.parse_qs(u.query)
                return self._send(200, self._ai_mask(agent_runner.history(int((qd.get("days") or ["7"])[0] or 7))))
            if u.path == "/api/agent/runlog":           # 作業1回分のログ
                from quote import agent_runner
                qd = urllib.parse.parse_qs(u.query)
                return self._send(200, self._ai_mask({"text": agent_runner.run_log((qd.get("f") or [""])[0])}))
            if u.path == "/api/agent/status":
                from quote import agent_runner
                return self._send(200, self._ai_mask(agent_runner.status(lite=q.get("lite") == "1"), q.get("lite") == "1"))
            if u.path == "/api/ping":                   # どのフォルダのアプリか(起動時の重複チェック用)。常駐アプリの生存確認にも使う
                import socket
                return self._send(200, {"app": "auto-quote", "data": str(ROOT), "base": str(BASE), "host": socket.gethostname(), "pid": os.getpid(), "url": _RUN.get("url")})
            if u.path == "/api/server/clients":          # 今つないでいるPC(常駐モニターの接続PC。2026-11-12)。update = GitHub の新しい版(トレイの通知。2026-12-19)
                from quote import updater as _up
                return self._send(200, {"clients": access_log.current(), "pid": os.getpid(), "update": _up.brief()})
            if u.path == "/api/update/status":           # GitHub に新しい版があるか(一覧の上の帯。2026-12-19)
                from quote import updater as _up
                return self._send(200, _up.status())
            if u.path in ("/buyq", "/buyq.html"):       # 仕入先FAX一括解析(前の名前: 仕入れ見積もり一括入力)(2026-12-11)
                return self._send(200, (ROOT / "app" / "buyq.html").read_bytes(), "text/html; charset=utf-8")
            if u.path == "/api/buyq/review":
                from quote import buy_quotes as bq
                return self._send(200, {"rows": bq.review_rows(), "jobs": _BUYQ_JOBS[-20:]})
            if u.path == "/api/purchase/similar":      # 購入品: 型番が頭・途中で似ている過去の物と価格(2026-12-14)
                from quote import purchase
                return self._send(200, purchase.similar(q.get("model") or "", q.get("id") or ""))
            if u.path == "/api/buyq/folder5":          # 【5】フォルダの資料の数・日時・まとめて解析の様子(2026-12-23)
                from quote import buy5_batch
                return self._send(200, buy5_batch.view(q.get("v") or ""))
            if u.path == "/api/buyq/format":           # 仕入先ごとのフォーマットと、再取得の進み具合(2026-12-26)
                from quote import buy_format as bf
                return self._send(200, {"run": bf.state(), **({} if q.get("run") else {"formats": bf.all_(), "fields": bf.FIELDS, "multi": bf.MULTI}), **({"ai": bf.ai_state(q["f"], int(q.get("p") or 1))} if q.get("f") else {})})
            if u.path == "/api/buyq/watch":            # 30分ごとに見るフォルダ(2026-12-24)
                from quote import buy_watch
                return self._send(200, {**buy_watch.view(), "local": self._local()})
            if u.path == "/api/buyq/list":              # 取り込んだ見積の全部と仕入先。v = 画面が持っている版。同じなら中身は送らない / jobs_only=1 は件数と取り込みの状況だけ
                from quote import buy_draw, buy_quotes as bq
                w = bq.view()
                full = not q.get("jobs_only") and q.get("v") != w["v"]
                return self._send(200, {"v": w["v"], "rows": w["rows"] if full else None, "suppliers": w["sup"] if full else None, "looking": buy_draw.RUN["left"],
                                        "count": {"rev": sum(r["status"] == "要確認" for r in w["rows"]), "pre": len({(r["file"], r["page"]) for r in w["rows"] if r.get("pre")}), "all": len({(r.get("file"), r.get("page") or 1) for r in w["rows"] if not r.get("pre")}), "sup": sum(1 for x in w["sup"] if x.get("n") and not x.get("new")), "noreg": w.get("noreg") or 0}, "jobs": [{k: v for k, v in j.items() if k != "sha"} for j in _BUYQ_JOBS[-30:]],
                                        "queue": {"wait": sum(1 for j in _BUYQ_JOBS if j["status"] == "待ち"), "running": sum(1 for j in _BUYQ_JOBS if j["status"] == "OCR中"),
                                                  "done": sum(1 for j in _BUYQ_JOBS if j["status"] == "済み"), "fail": sum(1 for j in _BUYQ_JOBS if j["status"] == "読めませんでした")}})
            if u.path == "/api/buyq/suppliers.xlsx":    # 仕入先の画面を Excel に(2026-12-23)
                from quote import supplier_excel as sx_
                data = sx_.export()
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(f"取引先一覧_{datetime.now():%y%m%d}.xlsx"))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return
            if u.path == "/api/buyq/suppliers":
                from quote import buy_quotes as bq
                return self._send(200, {"rows": [x for x in bq.supplier_table(hidden=True) if x.get("hidden")] if q.get("hidden") else bq.supplier_table()})      # hidden=1: 非表示の会社(「仕入先を追加」で選ぶ)
            if u.path == "/api/buyq/doc":               # 仕入れ見積の資料を開く(価格のクリック)。【5】仕入れ見積もり の中だけ
                rel = q.get("f") or ""
                src = (BUY_PDF / rel).resolve()
                if BUY_PDF.resolve() not in src.parents or not src.is_file():
                    return self._send(404, {"error": "資料が見つかりません"})
                if q.get("p") and src.suffix.lower() == ".pdf":              # 複数ページの資料の1ページだけ(2026-12-24)
                    import fitz
                    from quote.pdf_lock import PDF
                    with PDF, fitz.open(src) as d, fitz.open() as one:
                        n = min(max(int(q["p"]), 1), d.page_count) - 1
                        one.insert_pdf(d, from_page=n, to_page=n)
                        data = one.tobytes()
                    return self._send(200, data, "application/pdf")
                return self._send(200, src.read_bytes(), mimetypes.guess_type(src.name)[0] or "application/octet-stream")
            if u.path in ("/accounts", "/accounts.html"):   # 解析AIのアカウント設定(トレイから。2026-12-09)
                return self._send(200, (ROOT / "app" / "accounts.html").read_bytes(), "text/html; charset=utf-8")
            if u.path == "/api/ai/accounts":
                from quote import agent_runner
                return self._send(200, {"accounts": agent_runner.accounts(), "order": agent_runner.order_view(),
                                        "local": self._local(), "admin": True})
            if u.path == "/api/ai/names":              # AIの略称の一覧表(サーバーPCだけ。2026-12-22)
                from collections import Counter
                from quote import agent_runner, ai_names, archive, page_index
                for m in agent_runner._slow_info(agent_runner.config())["models"]:
                    ai_names.code(m)
                c = Counter(r.get("ai_by") for r in page_index.rows("all"))
                c.update(r.get("ai_by") for r in archive.rows())
                return self._send(200, {"rows": ai_names.table(c)})
            if u.path == "/api/ai/order":              # 優先順位の画面の今の状態(2026-12-22)
                from quote import agent_runner
                return self._send(200, {"order": agent_runner.order_view()})
            if u.path in ("/monitor", "/monitor.html"):   # 常駐モニター(ログ・接続PC・操作ログ。2026-11-16)
                return self._send(200, (ROOT / "app" / "monitor.html").read_bytes(), "text/html; charset=utf-8")
            if u.path == "/api/server/status":
                from quote import tray
                return self._send(200, {"pid": os.getpid(), "started_at": tray.STATE["started_at"], "url": _RUN.get("url"), "host": __import__("socket").gethostname(),
                                        "python": sys.version.split()[0], "tray": tray.STATE["tray"], "autostart": tray.autostart_on(),
                                        "data": str(ROOT), "clients": access_log.current(), "local": self._local(), "admin": True,
                                        "self_ips": sorted(_RUN.get("self_ips") or ()), "user_tasks": _user_tasks(), "ocr": __import__("quote.ocr_proc", fromlist=["state"]).state()})
            if u.path == "/api/server/waiting":          # 概要の待ち数: 解析AI(ページ)・白銅・シンクス(図面の枚数。2026-12-22 ユーザー指示)
                from quote import hakudo_auto, shinx_auto, shinx_web, agent_runner
                r = [x for x in _rows_cached("all") if x.get("extraction") == "TODO"]
                h, on = hakudo_auto.status(), shinx_auto.settings()["enabled"] and shinx_web.credential_status().get("found")
                s = shinx_auto.status() if on else {}
                ag = agent_runner.order_view()
                return self._send(200, {"ai": {"todo": len(r), "running": (ag.get("running") or {}).get("label")},
                                        "hakudo": {k: h.get(k) for k in ("enabled", "todo", "fail", "hold", "paused", "last", "last_at")},
                                        "shinx": {**{k: s.get(k) for k in ("todo", "fail", "hold", "last")}, "enabled": bool(on)}})
            if u.path == "/api/server/perf":             # 速さの記録(常駐モニター「サーバーとネットワーク」。2026-12-21)
                from quote import perf
                if q.get("check"):
                    perf.speed_check()
                return self._send(200, dict(perf.stats(), clients=perf.reports()))
            if u.path == "/api/speed/due":               # この PC が今 測ってよいか(1日1回・だれも使っていない時だけ。2026-12-23)
                from quote import perf
                done = perf.client_done(self._ip())
                return self._send(200, {"done": done, "go": not done and _quiet()})
            if u.path == "/api/speed/blob":              # PC ごとの速さ: 回線(NAS を通さない 1MB。2026-12-21)
                from quote import perf
                return self._send(200, perf.blob(int(q.get("kb") or 1024)), "application/octet-stream")
            if u.path == "/api/speed/nas":               # PC ごとの速さ: その時のサーバー → NAS の読み込み
                from quote import perf
                return self._send(200, perf.nas_probe())
            if u.path == "/api/server/log":              # ターミナルの文字(after=番号 の続き / day=YYYY-MM-DD の日のファイル)
                from quote import tray
                qd = urllib.parse.parse_qs(u.query)
                day = (qd.get("day") or [""])[0]
                if day:
                    return self._send(200, {"day": day, "lines": tray.read_day(day), "days": tray.log_days()})
                return self._send(200, {**tray.lines_after(int((qd.get("after") or ["0"])[0] or 0)), "days": tray.log_days()})
            if u.path == "/api/server/cmdlog":           # 読み取りAIの run.py 実行記録(day=YYYY-MM-DD。2026-11-25)
                qd = urllib.parse.parse_qs(u.query)
                return self._send(200, _cmd_log((qd.get("day") or [""])[0]))
            if u.path == "/api/server/access":           # 接続・操作の記録(logs/access/日付.jsonl。days 日分)
                qd = urllib.parse.parse_qs(u.query)
                return self._send(200, {"events": access_log.read_days(int((qd.get("days") or ["7"])[0] or 7)), "clients": access_log.current(),
                                      "known": access_log.known()})
            if u.path in ("/progress", "/progress.html"):
                return self._send(200, (ROOT / "app" / "progress.html").read_bytes(), "text/html; charset=utf-8")
            if u.path == "/api/progress":
                return self._send(200, self._ai_progress())
            if u.path in ("/market", "/market.html"):
                return self._send(200, (ROOT / "app" / "market.html").read_bytes(), "text/html; charset=utf-8")
            if u.path == "/api/market/pages":
                return self._send(200, {"rows": _market_pages(q.get("scope", "ocr"))})
            if u.path == "/api/market/page":
                d = _market_data()
                f, pg = q["file"], int(q.get("page") or 1)
                from quote import supplier_quotes as sq
                from quote.page_kind import KINDS
                recs = [r for r in d["records"] if r.get("source_file") == f and int(r.get("page") or 1) == pg]
                rev = [r for r in d["review"] if r.get("source_file") == f and int(r.get("page") or 1) == pg]
                meta = next((x for x in d["inventory"] if x.get("file") == f), {})
                src = next((x for x in d["sources"] if x.get("file") == f and int(x.get("page") or 1) == pg), {})
                oi = _ocr_index().get((f, pg)) or {}
                first = recs[0] if recs else {}
                ai_page = {"page_kind": oi.get("kind") or ("supplier_quote" if recs else None),
                           "supplier_name": (src.get("supplier_name") or meta.get("supplier_name") or first.get("supplier_name") or src.get("group") or "").removeprefix("prefix:") or None,
                           "doc_date": src.get("date") or meta.get("date") or first.get("doc_date"), "doc_no": first.get("doc_no"), "note": None}
                m = sq.merge_page(f, pg, recs, ai_page, [e for e in sq.load_edits() if e.get("file") == f])
                return self._send(200, {"file": f, "page": pg, "meta": {**meta, **src}, "records": m["records"], "page_values": m["page"],
                                        "review": rev, "kinds": KINDS, "page_fields": sq.PAGE_FIELDS, "record_fields": sq.RECORD_FIELDS,
                                        "kind_by": oi.get("kind_by")})
            if u.path == "/api/market/ocr":              # OCRの生データ(文字・位置・確からしさ)
                import gzip
                e = _ocr_index().get((q["file"], int(q.get("page") or 1))) or {}
                if not e.get("ocr"):
                    return self._send(404, {"error": "このページのOCRデータはありません(未読み取り)"})
                o = json.loads(gzip.open(MARKET / "ocr" / e["ocr"], "rt", encoding="utf-8").read())
                return self._send(200, {"ocr_file": e["ocr"], "kind": e, "data": o})
            if u.path.startswith("/mimg/"):              # /mimg/<幅>/<ファイル名>/<ページ>
                w, _, rest = u.path[6:].partition("/")
                width = 360 if w == "s" else 1600
                img = _market_img(urllib.parse.unquote(rest), width)
                return self._send(200, img[0], img[1]) if img else self._send(404, {"error": "not found"})
            if u.path in ("/api/accounts/reset_plan", "/api/accounts/reset_state"):      # 見積をすべて取り直す: 忠告に出す件数・進み具合
                from quote import supplier_basic
                return self._send(200, supplier_basic.reset_plan() if u.path.endswith("plan") else supplier_basic.reset_state())
            if u.path == "/api/accounts/basic":
                from quote import supplier_basic
                return self._send(200, supplier_basic.view())
            if u.path == "/api/shinx/settings":          # シンクスの設定と進み具合(2026-12-22)
                from quote import shinx_auto
                return self._send(200, shinx_auto.view())
            if u.path in ("/api/shinx/materials", "/api/shinx/stock"):      # 図面詳細のシンクスの欄: 選べる材質・在庫の板厚
                from quote import shinx_web
                qd = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
                try:
                    r = shinx_web.materials(qd.get("proc") or "K") if u.path.endswith("materials") else shinx_web.stock(qd.get("proc") or "K", qd.get("mat") or "")
                except Exception as ex:  # noqa: BLE001
                    return self._send(200, {"items": [], "error": str(ex) or type(ex).__name__})
                return self._send(200, {"items": r})
            if u.path == "/api/shinx/status":            # シンクスのアカウントがあるか(2026-12-22)。パスワードは返さない
                from quote import shinx_web
                return self._send(200, shinx_web.credential_status())
            if u.path == "/api/hakudo/status":           # 白銅のアカウント(Windowsの資格情報)があるか。パスワードは返さない
                from quote import material_quote as mq
                hw = _hakudo_mod()
                return self._send(200, hw.credential_status(mq.config().get("hakudo") or {}))
            if u.path.startswith("/api/hakudo/"):       # 材料候補の白銅入力(2026-10-30): 白銅の画面と同じ一覧を返す(.cache に置いて使い回す)
                from quote import material_quote as mq
                hw = _hakudo_mod()
                hc = mq.config().get("hakudo") or {}
                if u.path == "/api/hakudo/products":
                    return self._send(200, {"items": hw.products(hc)})
                if u.path == "/api/hakudo/processes":
                    return self._send(200, {"items": hw.processes(q.get("code", ""), hc)})
                if u.path == "/api/hakudo/sizes":
                    si = hw.size_items(q.get("code", ""), q.get("pc", ""), hc)
                    try:
                        base = hw.base_sizes(q.get("code", ""), hc) if si.get("ok") else []
                    except Exception:  # noqa: BLE001   基本寸法の候補が取れなくても寸法の欄は出す
                        base = []
                    return self._send(200, {**si, "base": base})
                if u.path == "/api/hakudo/auto_status":     # 白銅の自動見積の進み具合
                    from quote import hakudo_auto
                    from quote import shinx_auto
                    return self._send(200, shinx_auto.merge(hakudo_auto.status(q.get("force") == "1")))
                if u.path == "/api/hakudo/deliveries":
                    try:
                        return self._send(200, hw.deliveries(hc))
                    except OSError as ex:               # 白銅の返事が 500・つながらない等(HTTPError・URLError・時間切れ)。長いエラーの代わりに何をすればよいかを1行で
                        msg = hw.net_message(ex)
                        print("お届け先の一覧: " + msg)
                        return self._send(200, {"logged_in": False, "items": [], "default": "", "error": msg})
                if u.path == "/api/hakudo/auto":         # 解析値(AIの1番目の候補)を白銅の一覧に当てはめ直す
                    rec = store.load(store.find(q["id"]))
                    cands = sorted([c for c in rec.get("material_candidates") or [] if c.get("supplier") == "hakudo" and c.get("status", "ok") == "ok"],
                                   key=lambda c: c.get("rank") or 99)
                    ana = dict(cands[0]) if cands else {}
                    if ana and ana.get("qty") in (None, ""):
                        ana["qty"] = mq.choice(rec, "hakudo").get("qty")
                    return self._send(200, {"analysis": ana, "auto": hw.auto_select(ana, hc) if ana else None})
            if u.path == "/api/material_curves":         # 材料ごとのタブ(白銅曲線・ユーザー曲線・補正案。2026-10-30)
                from quote import material_curves as mc
                corr = yaml.safe_load((CONFIG / "corrections.yaml").read_text(encoding="utf-8")) or {}
                def _recs():
                    from quote import archive
                    return [(sc, r) for sc in ("work", "done") for _, r in store.load_many(store.iter_json(sc), cached=True)] + [("done", r) for r in archive.recs()]
                d = mc.cached(_recs, est(), corr)
                cur = None
                if q.get("id") and store.find(q["id"]):
                    rec = store.load(store.find(q["id"]))
                    em = (rec.get("estimate") or {}).get("material") or {}
                    cur = {"grade": (rec.get("material") or {}).get("grade"), "kg": em.get("stock_kg"),
                           "calc": em.get("calc_yen_per_piece"), "yen": em.get("yen_per_piece"), "source": em.get("source")}
                return self._send(200, {**d, "drawing": cur})
            if u.path == "/api/records":
                scope = q.get("scope", "all")
                if scope == "archive":                 # 【7】archive は索引から(図面のファイルは開かない)
                    from quote import archive
                    return self._send(200, {"rows": archive.rows(), "rule_version": est().rules["rule_version"]})
                lim = int(q.get("limit") or 0)
                if scope == "all" and q.get("since"):      # 画面が持っている番号より後に変わった行だけ(2026-12-22)
                    from quote import page_index
                    page_index.start()
                    rv = _rule_version()
                    bd = page_index.building()
                    if bd:                                 # 初めて控えを作っている間: 読めた分だけ先に出す(新しい図面から読んでいる)
                        return self._send(200, {"rows": store.newest_first(page_index.partial_rows()), "building": bd, "rule_version": rv})
                    d = page_index.delta(q["since"])
                    if d is not None:
                        return self._send(200, {**d, "delta": True, "rule_version": rv, "nas_error": page_index.nas_error()})
                    return self._send(200, page_index.full_gz(rv), gz=True)
                rows = store.newest_first(_rows_cached(scope))
                if lim > 0:
                    return self._send(200, {"rows": _quick(rows, lim, q.get("per_group")), "total": len(rows), "partial": True, "rule_version": est().rules["rule_version"]})
                return self._send(200, {"rows": rows, "rule_version": est().rules["rule_version"]})
            if u.path == "/api/record":
                p = store.find(q["id"])
                from quote import ai_names
                return self._send(200, ai_names.mask_rec(store.load(p))) if p else self._send(404, {"error": "no record"})
            if u.path == "/api/techs/material_image":    # テックスの材料番号の画面(簡易自動入力\DATA\docs\作業指示\材料番号をここから選択.png)
                from quote import techs_export
                img = techs_export.material_image(techs_export.config())
                if not img:
                    return self._send(404, {"error": "画像がありません"})
                return self._send(200, img.read_bytes(), "image/png")
            if u.path == "/api/techs/config":            # 「自動入力の準備」の設定(保存先など)
                from quote import techs_export
                return self._send(200, techs_export.config())
            if u.path == "/api/techs/status":            # 「自動入力」の進み具合(exe が受け取ったか・終わったか)
                from quote import techs_export
                j = techs_export.job_public(q.get("job") or "")
                return self._send(200, j or {"state": "missing"})
            if u.path == "/api/techs/me":                # このPCで自動入力が使えるか(「自動入力」ボタンのランプ)
                from quote import techs_export
                return self._send(200, techs_export.client_info(self.client_address[0]))
            if u.path == "/api/techs/register_bat":      # 設定 → 自動入力: 「このPCで自動入力を使えるようにする」bat をダウンロード(2026-10-29)
                # 2026-12-20: テックス自動入力は【6】DATA の中。サーバーPC は exe をそのまま登録、ほかの PC は exe を見積アプリから受け取って
                #             %LOCALAPPDATA%\TechsInput に入れてから登録する(NAS は要らない)
                from quote import techs_export
                exe = str(techs_export.exe_path())
                server = "http://" + (self.headers.get("Host") or "")     # 登録したら exe がこの見積アプリに「このPCは登録済み」と知らせる
                head = ("@echo off\r\n"
                        "rem このPCで、見積アプリの「自動入力」から テックス入力(TechsInput.exe) が起動するように登録します。\r\n"
                        "rem 登録はこのユーザーだけ(管理者権限は不要)。テックス入力が新しくなった時も、これを実行すれば入れ替わります。\r\n")
                if self._local():
                    text = head + (f'if not exist "{exe}" (\r\n'
                                   "  echo テックス入力の exe がまだありません。自動見積もりアプリサーバー初期設定.bat の「テックス自動入力」を実行してください。\r\n"
                                   "  pause\r\n  exit /b 1\r\n)\r\n"
                                   f'start "" "{exe}" --register --server "{server}"\r\n')
                else:
                    text = head + ('set "D=%LOCALAPPDATA%\\TechsInput"\r\n'
                                   'set "Z=%TEMP%\\techsinput_client.zip"\r\n'
                                   "echo 見積アプリからテックス入力を受け取っています…\r\n"
                                   f'curl.exe -s -f --noproxy "*" -o "%Z%" "{server}/api/techs/client.zip"\r\n'
                                   "if errorlevel 1 (\r\n"
                                   "  echo 受け取れませんでした。見積アプリ（サーバーPC）が動いているか、サーバーPCで初期設定の「テックス自動入力」が済んでいるか確かめてください。\r\n"
                                   "  pause\r\n  exit /b 1\r\n)\r\n"
                                   "taskkill /im TechsInput.exe /f >nul 2>nul\r\n"
                                   'if exist "%D%\\DATA\\bin" rmdir /s /q "%D%\\DATA\\bin"\r\n'
                                   'if not exist "%D%" mkdir "%D%"\r\n'
                                   'tar -xf "%Z%" -C "%D%"\r\n'
                                   "if errorlevel 1 (\r\n  echo 展開できませんでした。\r\n  pause\r\n  exit /b 1\r\n)\r\n"
                                   'del "%Z%" >nul 2>nul\r\n'
                                   f'start "" "%D%\\DATA\\bin\\TechsInput\\TechsInput.exe" --register --server "{server}"\r\n')
                data = text.encode("cp932", errors="replace")     # 日本語の Windows の bat は Shift-JIS で読む
                name = "このPCで自動入力を使えるようにする.bat"
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Disposition", "attachment; filename=\"techs_register.bat\"; filename*=UTF-8''" + urllib.parse.quote(name))
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(data)
                except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                    pass
                return None
            if u.path == "/api/techs/client.zip":        # ほかの PC 用: テックス入力の exe と設定(2026-12-20)
                from quote import techs_export
                z = techs_export.client_zip()
                if not z:
                    return self._send(404, {"error": "テックス入力の exe がまだありません(サーバーPCで初期設定の「テックス自動入力」を実行してください)"})
                data = z.read_bytes()
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(data)
                except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                    pass
                return None
            if u.path == "/api/techs/job":               # exe(どのPCでも)が入力データを受け取る(2026-10-29)
                from quote import techs_export
                d = techs_export.job_payload(q.get("job") or "", q.get("pc") or "", self.client_address[0], q.get("rv"))
                return self._send(404 if d.get("error") else 200, d)
            if u.path == "/api/pricing":                # 訂正画面の「金額の計算と決定」
                from quote import pricing_edit
                return self._send(200, pricing_edit.view(est(), store.load(store.find(q["id"]))))
            if u.path == "/api/ui":                    # 画面の設定(一括修正で直せる項目)
                from quote import facts
                ui = yaml.safe_load((CONFIG / "ui.yaml").read_text(encoding="utf-8")) if (CONFIG / "ui.yaml").exists() else {}
                bulkable = [{"key": "status", "label": "状態(TODO=再解析 / SKIP / OK / 要確認)", "type": "status"}] + \
                           [{k: f[k] for k in ("key", "label", "type", "choices") if k in f} for f in facts.FIELDS if f["type"] in ("text", "num", "choice", "bool")]
                return self._send(200, {"bulk_fields": (ui or {}).get("bulk_fields") or ["customer", "category", "status"],
                                        "bulkable": bulkable, "choices": facts.choices(), "status_choices": store.STATUS_CHOICES + ["UNDO_TODO", "ARCHIVE", "RESTORE", "DELETE"],
                                        "archive_count": __import__("quote.archive", fromlist=["x"]).count()})
            if u.path == "/api/facts":
                from quote import ai_names as _an, facts
                p = store.find(q["id"])
                rec = store.load(p)
                return self._send(200, {"fields": [{k: f[k] for k in ("key", "label", "type", "choices") if k in f} for f in facts.FIELDS],
                                        "choices": facts.choices(), "current": facts.current(rec),
                                        "reasons": (rec.get("quality") or {}).get("review_reasons") or [],
                                        "edits": _an.mask_edits(rec.get("fact_edits")), "extraction": _an.mask_ext(rec.get("extraction")),
                                        "reanalyze_history": _an.mask_edits(rec.get("reanalyze_history")), "memos": store.user_memos(rec),
                                        "conflicts": rec.get("ai_conflicts") or {},
                                        "material": __import__("quote.material_quote", fromlist=["x"]).view(rec)})
            if u.path == "/api/similar":
                # 一度探した結果は保存して、次からはすぐ返す(新しく来た図面は含まない)。「最新と類似を更新」(refresh=1)で探し直す(2026-11-20 ユーザー指示)
                import hashlib
                sim_dir = CACHE / "similar"
                cf = sim_dir / (hashlib.sha1(str(q["id"]).encode("utf-8")).hexdigest()[:20] + ".json")
                if not q.get("refresh"):
                    try:
                        return self._send(200, {**json.loads(cf.read_text(encoding="utf-8")), "cached": True})
                    except (OSError, ValueError):
                        pass
                from quote import similar
                p = store.find(q["id"])
                if not p:
                    return self._send(404, {"error": "ページが見つかりません"})
                from quote import archive
                pool = [(r, sc) for sc in ("work", "done") for _, r in store.load_many(store.iter_json(sc), cached=True)] + [(r, "archive") for r in archive.recs()]
                res = {**similar.find_similar(store.load(p), pool), "searched_at": datetime.now().isoformat(timespec="seconds")}
                try:
                    sim_dir.mkdir(parents=True, exist_ok=True)
                    cf.write_text(json.dumps({**res, "id": q["id"]}, ensure_ascii=False, default=str), encoding="utf-8")
                except OSError:
                    pass
                return self._send(200, {**res, "cached": False})
            if u.path == "/api/material_near":
                from quote import material_db
                rec = store.load(store.find(q["id"]))
                m, e = rec.get("material") or {}, (rec.get("estimate") or {}).get("material") or {}
                inv = {v: k for k, v in material_db.FINISH_TO_FORM.items()}
                rows = material_db.nearest(est(), m.get("grade"), inv.get(m.get("supply_code")), e.get("stock_dims_mm") or [])
                return self._send(200, {"rows": rows})
            if u.path == "/api/corrections":
                return self._send(200, yaml.safe_load((CONFIG / "corrections.yaml").read_text(encoding="utf-8")))
            if u.path == "/api/input_pc":                 # 「自分の図面のみ」と「入力PC」の列(2026-12-25)
                from quote import input_pc
                return self._send(200, input_pc.view(self._pc()))
            if u.path in ("/stock", "/stock.html"):      # 材料在庫のページ(2026-12-25)
                return self._send(200, (ROOT / "app" / "stock.html").read_bytes(), "text/html; charset=utf-8")
            if u.path in ("/api/stock", "/api/stock/xlsx", "/api/stock/mode", "/api/stock/items", "/api/stock/items/xlsx"):      # 旋盤・材料在庫(2026-12-25)
                from quote import stock, stock_items
                if u.path == "/api/stock/mode":          # 一覧が使う: 旋盤モードか・「材料在庫」ボタンを出すか
                    s = stock.load()
                    return self._send(200, {"lathe": bool(s.get("lathe")), "on": bool(s.get("on")), "no_suppliers": bool(s.get("no_suppliers")), "top": bool(stock_items.load()["top"])})
                if u.path == "/api/stock/items":
                    return self._send(200, stock_items.view(_rows_cached("all")))
                if u.path == "/api/stock":
                    return self._send(200, stock.past(q["id"]) if q.get("id") else stock.view())
                it = u.path == "/api/stock/items/xlsx"
                blob = stock_items.to_xlsx(stock_items.view(_rows_cached("all"))["rows"]) if it else stock.to_xlsx(stock.shown())
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(f"{'材料在庫' if it else '材料価格表'}_{datetime.now():%y%m%d}.xlsx"))
                self.send_header("Content-Length", str(len(blob)))
                self.end_headers()
                self.wfile.write(blob)
                return
            if u.path.startswith("/api/corr/"):           # 補正値の履歴・Excel(2026-12-25)
                return self._corr_get(u.path, q)
            if u.path.startswith(("/api/qform", "/api/quote/", "/api/customers", "/api/listx")):   # 見積書出力・見積書フォーマット・客先設定(2026-12-20)
                return self._qsheet("GET", u, q, {})
            if u.path == "/api/process_times":            # 加工工程の時間(設定 → 補正値。2026-12-20)
                from quote import process_times
                return self._send(200, process_times.overview(est()))
            if u.path == "/api/actual":
                from quote import actuals
                p = store.find(q["id"])
                rec = store.load(p)
                e = est()
                qty = int(((actuals.normalize(rec.get("actual")) or {}).get("sell") or {}).get("qty")
                          or (rec.get("header") or {}).get("quantity") or 1)
                model = actuals.model_breakdown(e, rec, qty) if (rec.get("estimate") or {}).get("unit_price") is not None else None
                return self._send(200, {"actual": actuals.normalize(rec.get("actual")), "compare": actuals.compare(e, rec), "model": model,
                                        "choices": {"cats": actuals.BUY_CATS, "processes": actuals.PROCESSES,
                                                    "results": actuals.RESULTS, "tags": actuals.TAGS},
                                        "header": rec.get("header"), "qty": (rec.get("estimate") or {}).get("qty")})
            if u.path == "/api/actuals":
                from quote import actuals
                from quote import archive
                recs = [r for sc in ("work", "done") for _, r in store.load_many(store.iter_json(sc), cached=True)] + archive.recs()
                infl = (yaml.safe_load((ROOT / "calibration" / "settings.yaml").read_text(encoding="utf-8")) or {}).get("inflation", {})
                use_infl = q.get("inflation", "1") == "1"
                return self._send(200, actuals.summarize(est(), recs, infl if use_infl else {}, use_lost=q.get("lost") == "1"))
            if u.path == "/api/company":
                from quote import company as _co
                return self._send(200, _co.load())
            if u.path.startswith("/hires/"):        # 図面詳細で図面をクリック → 画面いっぱいに出す高解像度(長い辺 4000px。PDFから作って再利用)
                return self._thumb(u.path[7:], 4000, "hires")
            if u.path.startswith("/clip/"):         # 全体表示で囲んだ所の部分拡大(2026-12-25)
                return self._clip(u.path[6:], q.get("r") or "")
            if u.path.startswith("/thumb/"):        # タイル表示用の小さい図面画像(.cache/thumbs に作って再利用)
                return self._thumb(u.path[7:])
            if u.path.startswith("/work/"):
                return self._file(WORK, u.path[6:])
            if u.path.startswith("/done/"):
                return self._file(DONE, u.path[6:])
            if u.path.startswith("/archive/"):
                return self._file(ARCHIVE, u.path[9:])
            if u.path.startswith("/out/"):
                return self._file(OUT, u.path[5:])
            return self._send(404, {"error": "not found"})
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            return None    # ブラウザ側が先に切った。害は無い
        except Exception as ex:  # noqa: BLE001
            traceback.print_exc()
            return self._send(500, {"error": str(ex)})

    def do_POST(self):
        """画面からの操作。終わったら操作ログに1行(常駐アプリの「操作ログ」で1週間分を見る。2026-11-12)"""
        try:
            return self._do_post()
        finally:
            try:
                from quote import access_log
                path = urllib.parse.urlparse(self.path).path
                extra = urllib.parse.unquote(self.headers.get("X-Relpath") or self.headers.get("X-Filename") or "") if path == "/api/upload" else ""
                access_log.op(self.client_address[0], path, getattr(self, "_last_body", None), getattr(self, "_code", 0), extra)
            except Exception:  # noqa: BLE001  ログが書けなくても操作は止めない
                pass

    def _ip(self) -> str:
        ip = self.client_address[0]
        return ip[7:] if ip.startswith("::ffff:") else ip

    def _gate(self, path: str, post: bool) -> bool:
        """接続の許可(2026-12-21 ユーザー指示)。サーバーPC・許可した端末・パスワードを入れた端末だけ通す。
        通さない時はここで返事をして True(画面 = パスワードを入れる画面 / API = 401)"""
        self._set_cookie, self._dev, self._peer = None, None, False
        if self._local():
            return False
        from quote import access_control as ac, access_log as al
        tok = ac.token_from(self.headers.get("Cookie"))
        if not tok:
            tok = ac.new_token()
            self._set_cookie = ac.cookie_header(tok)
        self._dev = tok
        if path in ("/api/ping", "/api/auth/state", "/api/auth/login", "/favicon.ico"):
            return False
        ip = self._ip()
        if ac.is_allowed(tok):
            ac.seen(tok, ip, al.name_of(ip), False)
            return False
        if ac.is_open():                                 # 「パスワードなしの接続を許す」にしている時だけ(初期設定は許さない。2026-12-22 ユーザー指示)
            ac.auto_allow(tok, ip, al.name_of(ip))
            return False
        # テックス自動入力の exe はクッキーを持たないので、許可済みのブラウザと同じ PC(IP)なら通す
        if path in ("/api/techs/job", "/api/techs/job_result", "/api/techs/hello") and ac.allowed_ip(ip):
            return False
        from quote import maint
        if maint.monitor_path(path) and maint.bare():     # 導入したばかりのサーバー: ほかの見積サーバーの PC からは常駐モニターだけ入れる(2026-12-23 ユーザー指示)
            from quote import netcheck
            if (not post or self._same_origin()) and netcheck.is_server(ip):
                self._peer = True
                return False
        page = not post and not path.startswith("/api/")
        ac.seen(tok, ip, al.name_of(ip), page)
        if ac.is_allowed(tok):                            # 先に許可してあった IP(これまでの接続PC・接続PCの一覧のチェック)から来た
            return False
        if page:
            return self._send(401, (ROOT / "app" / "login.html").read_bytes(), "text/html; charset=utf-8") or True
        self._send(401, {"error": "このPCは接続を許可されていません。画面を開き直して、パスワードを入れるか サーバーPCで許可してもらってください",
                         "auth": "required"})
        return True

    def _auth_post(self, sp: str):
        """接続の許可の操作(2026-12-21)。JSON だけ受ける(ほかのサイトから勝手に送られないように)"""
        from quote import access_control as ac, access_log as al
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            return self._send(415, {"ok": False, "error": "JSON で送ってください"})
        ip = self._ip()
        by = al.who(ip)
        try:
            n = int(self.headers.get("Content-Length") or 0)
            b = json.loads(self.rfile.read(min(n, 4096)).decode("utf-8")) if n else {}
        except Exception:  # noqa: BLE001
            b = {}
        if not isinstance(b, dict):
            b = {}
        self._last_body = {}                        # 操作ログにパスワードを残さない
        if sp == "/api/auth/login":
            if self._local():
                return self._send(200, {"ok": True})
            return self._send(200, ac.login(getattr(self, "_dev", None) or ac.new_token(), ip, al.name_of(ip), b.get("password"), by))
        if not self._admin():
            return self._no_admin()
        if sp == "/api/auth/password":
            if not self._local():
                from quote import maint
                try:
                    b = maint.unseal(self._dev or "", sp, b)
                except ValueError as ex:
                    return self._send(200, {"ok": False, "error": str(ex)})
            return self._send(200, ac.set_password(b.get("new"), b.get("confirm"), by))
        if sp == "/api/auth/password_clear":
            return self._send(200, ac.clear_password(by))
        if sp == "/api/auth/open":
            return self._send(200, ac.set_open(b.get("on") is True, by))
        if sp == "/api/auth/device":
            return self._send(200, ac.set_device(str(b.get("id") or ""), bool(b.get("allowed")), by))
        if sp == "/api/auth/ip":
            return self._send(200, ac.set_ip(str(b.get("ip") or ""), bool(b.get("allowed")), by))
        return self._send(404, {"ok": False, "error": "not found"})

    def _pc(self) -> str:
        from quote import input_pc
        return input_pc.key(self._ip(), self._local())

    def _who(self) -> str:
        from quote import access_log as al
        return al.who(self._ip())

    @staticmethod
    def _curves_reset() -> None:
        try:
            from quote import material_curves
            material_curves.invalidate()
        except Exception:  # noqa: BLE001
            pass

    def _corr_get(self, sp: str, q: dict):
        """補正値の履歴の一覧・Excel の書き出し"""
        from quote import corr_book as cb
        if sp == "/api/corr/list":
            cb.ensure()
            return self._send(200, cb.rows())
        if sp == "/api/corr/xlsx":
            names = q.get("names") != "0"
            if q.get("id"):
                data = cb.data_of(q["id"])
                nm = f"補正値_{q['id']}.xlsx"
            else:
                data, nm = cb.current(), f"補正値_{datetime.now():%Y%m%d_%H%M}.xlsx"
            rs = _rows_cached("all")
            from collections import Counter
            grades = [g for g, _ in Counter(r.get("grade") for r in rs if r.get("grade")).most_common(60)]
            from quote import process_times
            blob = cb.to_xlsx(data, names, est(), grades, [v["vkey"] for v in process_times.overview(est())["variants"]])
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(nm))
            self.send_header("Content-Length", str(len(blob)))
            self.end_headers()
            self.wfile.write(blob)
            return
        return self._send(404, {"error": "not found"})

    def _corr_post(self, sp: str, b: dict):
        """補正値: 画面の値・Excel・履歴 → 変わる所の確認と試算 → 保存(全案件 / 今後だけ)。試算は LOCK の外でする"""
        import base64
        from quote import corr_book as cb
        by = self._who()
        try:
            if sp == "/api/corr/backup":
                return self._send(200, {"ok": True, "entry": cb.note("バックアップ", by, str(b.get("name") or "").strip()[:40], force=True)})
            if sp == "/api/corr/hide":
                return self._send(200, cb.hide(list(b.get("ids") or []), b.get("on") is not False))
            if sp == "/api/corr/take":
                return self._send(200, cb.take(by))
            if sp not in ("/api/corr/check", "/api/corr/save"):
                return self._send(404, {"error": "not found"})
            src, bad, name = str(b.get("src") or "form"), [], str(b.get("name") or "")[:60]
            cur = cb.current()
            if src == "excel":
                r = cb.parse(base64.b64decode(b.get("data") or ""), b.get("weight") is not False)
                new, bad, kind, ch = r["data"], r["bad"], "Excelで入力", r["changes"]
            else:
                if src == "history":
                    new, kind = cb.data_of(str(b.get("id") or "")), "戻す"
                elif src == "first":
                    new, kind = cb.first(), "初期値に戻す"
                else:
                    pt, kind = b.get("ptimes") or {}, "保存"
                    new = cb.with_values({"corr": {**cur["corr"], **(b.get("corr") or {})}, "ptimes": cur["ptimes"]},
                                         {f"{g}|{k}": v for g, s in (("base", "base"), ("var", "variants"), ("sc", "setup_count")) for k, v in (pt.get(s) or {}).items()})
                ch = cb.changes(cur, new)
            if sp == "/api/corr/check":
                recs = [r for _p, r in store.load_many(store.iter_json("all"), cached=True)]
                return self._send(200, {"changes": ch, "bad": bad, "trial": cb.trial(est(), new, recs)})
            mode = "future" if b.get("mode") == "future" else "all"
            with LOCK:
                r = cb.apply(new, kind, by, name, mode)
                self._curves_reset()
                n = store.recalc_all(est()) if mode == "all" else 0
            return self._send(200, {"ok": True, "changes": len(ch), "recalculated": n, "bad": bad})
        except ValueError as ex:
            return self._send(400, {"error": str(ex)})

    def _maint_post(self, sp: str):
        from quote import access_log as al, maint
        by = al.who(self._ip())
        if sp in ("/api/maint/key", "/api/maint/key_clear", "/api/maint/limit") and not self._local():      # 鍵を決める・消すのはサーバーPCの画面からだけ
            return self._send(403, {"ok": False, "error": "保守用の鍵は、サーバーPCの画面からだけ決められます"})
        try:
            b = self._secret_body() if sp in ("/api/maint/unlock", "/api/maint/key") else self._body() if sp == "/api/maint/limit" else {}
        except ValueError as ex:
            return self._send(200, {"ok": False, "error": str(ex)})
        if sp == "/api/maint/unlock":
            return self._send(200, {"ok": True} if self._local() else maint.unlock(self._dev or "", self._ip(), b.get("key"), by))
        if sp == "/api/maint/leave":
            return self._send(200, maint.leave(getattr(self, "_dev", None), by))
        if sp == "/api/maint/key":
            return self._send(200, maint.set_key(b.get("new"), b.get("confirm"), by))
        if sp == "/api/maint/limit":                       # 8時間で閉じる / 制限なし(2026-12-25 ユーザー指示)
            return self._send(200, maint.set_limit(b.get("on") is True, by))
        if sp == "/api/maint/key_clear":
            return self._send(200, maint.clear_key(by))
        return self._send(404, {"ok": False, "error": "not found"})

    def _admin(self) -> bool:
        """常駐モニターの操作をしてよいか(2026-12-23 ユーザー指示)。サーバーPC、または つなぐ事を許可した PC。
        サーバーPCで保守用の鍵を決めてある時は、鍵を入れた PC だけ"""
        if self._local():
            return True
        if not self._same_origin():
            return False
        if getattr(self, "_peer", False):
            return True
        from quote import maint
        return maint.may_open(getattr(self, "_dev", None), self._ip())

    def _same_origin(self) -> bool:
        """ほかのサイトの画面から勝手に操作されないように"""
        o = self.headers.get("Origin")
        return not o or urllib.parse.urlparse(o).netloc.lower() == (self.headers.get("Host") or "").lower()

    def _no_admin(self):
        return self._send(403, {"ok": False, "auth": "maint", "message": "保守用の鍵が必要です(常駐モニターを開き直して入れてください)",
                                "error": "この操作には、保守用の鍵が必要です。常駐モニターを開き直して、鍵を入れてください"})

    def _local(self) -> bool:
        """サーバーPC(このPC)からのアクセスか。localhost でも、このPCの LAN のアドレスで開いても同じ扱い(2026-12-19)"""
        ip = self.client_address[0]
        if ip.startswith("::ffff:"):
            ip = ip[7:]
        return ip in ("127.0.0.1", "::1") or ip in (_RUN.get("self_ips") or ())

    def _do_post(self):
        from quote import access_log
        access_log.touch(self.client_address[0], self.path)
        _sp = urllib.parse.urlparse(self.path).path
        if self._gate(_sp, True):                          # 接続の許可(2026-12-21 ユーザー指示)
            return None
        _RUN["last_post"] = time.time()                 # 自動更新は、最後の操作から数分たってから(2026-12-19)
        if _sp.startswith("/api/auth/"):
            return self._auth_post(_sp)
        if _sp.startswith("/api/maint/"):                  # 保守用の鍵(2026-12-23)
            return self._maint_post(_sp)
        if _sp == "/api/speed/report":                     # PC ごとの速さの結果(1日1回、何もしていない時に自動で。2026-12-21)
            from quote import perf
            try:
                n = int(self.headers.get("Content-Length") or 0)
                b = json.loads(self.rfile.read(min(n, 8192)).decode("utf-8")) if n else {}
            except Exception:  # noqa: BLE001
                b = {}
            self._last_body = {}
            from quote import access_log as _alr
            return self._send(200, perf.report(self._ip(), _alr.who(self._ip()), b if isinstance(b, dict) else {}))
        if _sp == "/api/server/netfix":                    # つながらない時の自動設定(押した物だけ。管理者が要る物は Windows の確認が出る。2026-12-20)
            if not self._local():
                return self._send(403, {"error": "この操作は、サーバーPCの常駐モニターからだけできます"})
            from quote import netcheck
            key = str(self._body().get("key") or "")
            r = netcheck.fix(key)
            print(f"常駐モニター: つながらない時の設定 {key}: {r.get('message')}")
            return self._send(200, r)
        if _sp in ("/api/server/autostart", "/api/server/restart", "/api/server/open_logs", "/api/server/ai_run", "/api/server/ocr_fix"):
            # トレイのメニューと同じ操作を常駐モニターから(2026-12-19 ユーザー指示)。サーバーPCの画面からだけ
            if not (self._local() if _sp.endswith("open_logs") else self._admin()):   # フォルダを開く窓はサーバーPCの画面に出るので、サーバーPCからだけ
                return self._no_admin()
            from quote import tray as _tray
            if _sp == "/api/server/autostart":
                on = bool(self._body().get("on"))
                try:
                    _tray.set_autostart(on)
                except Exception as ex:  # noqa: BLE001
                    return self._send(200, {"ok": False, "message": f"自動起動の設定を変えられませんでした(設定・権限を確認): {ex}"})
                print(f"常駐モニター: Windows起動時の自動起動を{'オン' if on else 'オフ'}にしました")
                return self._send(200, {"ok": True, "on": _tray.autostart_on()})
            if _sp == "/api/server/open_logs":
                _tray.LOG_DIR.mkdir(parents=True, exist_ok=True)
                if sys.platform == "win32":
                    os.startfile(str(_tray.LOG_DIR))
                return self._send(200, {"ok": True})
            if _sp == "/api/server/ocr_fix":            # OCR の部品を直す(2026-12-24 ユーザー指示)
                from quote import ocr_proc
                return self._send(200, ocr_proc.fix())
            if _sp == "/api/server/restart":
                print("常駐モニターから再起動します")
                from quote import updater as _up
                self._send(200, {"ok": True, "message": "見積アプリを起動し直します(十数秒)"})
                threading.Timer(0.8, _up.restart).start()
                return
            b = self._body()                            # /api/server/ai_run: Claude・Gemini で解析(トレイの「Claudeで解析する」と同じ)
            which = b.get("which") if b.get("which") in ("gemini", "chatgpt") else "claude"
            level = "medium" if b.get("level") == "medium" else "low"
            from quote import agent_runner as _ar, store as _st
            if not _ar.find_claude(None, which) or not _ar._logged_in(which) or _ar.ai_order.load()["now"][which] == "off":
                return self._send(200, _ar.use_claude(level, "常駐モニター", which))
            if _ar.status(lite=True).get("running"):
                return self._send(200, {"ok": False, "message": "今、解析AIが動いています。終わってから(または止めてから)にしてください"})
            n = len(_st.todo_pages())
            if not n:
                return self._send(200, {"ok": False, "message": "読み取り待ちのページがありません"})
            print(f"常駐モニター: {_ar.ai_order.LABEL[which]} で解析する が押されました({n}ページ)")
            threading.Thread(target=_ar.use_claude, args=(level, "常駐モニター", which), daemon=True).start()
            return self._send(200, {"ok": True, "message": f"読み取り待ち {n} ページを{_ar.ai_order.LABEL[which]}で解析します(準備に数十秒)"})
        if urllib.parse.urlparse(self.path).path == "/api/server/quit":    # 常駐モニターの「終了」(このPCからだけ。2026-11-16)
            if not self._local():
                return self._send(403, {"error": "終了は、見積アプリが動いているPCからだけできます"})
            from quote import tray as _tray
            print("常駐モニターから終了しました")
            self._send(200, {"ok": True})
            threading.Timer(0.5, _tray.quit_now).start()
            return
        _pp = urllib.parse.urlparse(self.path).path
        if _pp in ("/api/update/check", "/api/update/apply", "/api/update/auto"):   # GitHub からの更新。常駐モニター(サーバーPC)からだけ(2026-12-19 ユーザー指示: クライアントには出さない)
            if not self._admin():
                return self._no_admin()
            from quote import updater as _up
            if _pp == "/api/update/auto":                      # 自動更新のオン・オフ(2026-12-24 ユーザー指示)
                return self._send(200, _up.set_auto(off=bool(self._body().get("off"))))
            if _pp == "/api/update/check":
                return self._send(200, _up.check())
            print(f"更新する が押されました({self.client_address[0]})")
            return self._send(200, _up.apply())
        if _pp in ("/api/accounts/basic", "/api/accounts/reset", "/api/server/pc_user"):      # 連携アカウントの基本情報・だれの PC か(サーバーPCからだけ。2026-12-22)
            if not self._admin():
                return self._no_admin()
            b = self._body()
            try:
                if _pp.endswith("pc_user"):
                    return self._send(200, {"known": access_log.set_user(str(b.get("key") or ""), b.get("user"))})
                from quote import supplier_basic
                if _pp.endswith("reset"):
                    return self._send(200, supplier_basic.reset(b.get("suppliers") or [], est, LOCK))
                return self._send(200, supplier_basic.save(b))
            except ValueError as ex:
                return self._send(400, {"error": str(ex)})
        if _pp == "/api/shinx/settings":
            from quote import shinx_auto
            b = self._body()
            try:
                shinx_auto.resume() if b.get("resume") else shinx_auto.save_settings(b)
            except ValueError as ex:
                return self._send(400, {"error": str(ex)})
            return self._send(200, shinx_auto.view())
        if _pp in ("/api/shinx/account", "/api/shinx/account/delete"):     # シンクスのアカウント(2026-12-22)。白銅と同じくサーバーPCからだけ
            if not self._admin():
                return self._no_admin()
            from quote import shinx_web
            if _pp.endswith("/delete"):
                return self._send(200, shinx_web.delete_account())
            try:
                b = self._secret_body()
            except ValueError as ex:
                return self._send(200, {"ok": False, "message": str(ex)})
            self._last_body = {"user": "(伏せ字)"}
            return self._send(200, shinx_web.save_account(str(b.get("user") or ""), str(b.get("password") or "")))
        if _pp in ("/api/hakudo/account", "/api/hakudo/account/delete"):   # 白銅のアカウント入力画面(2026-12-19)。パスワードが通るのでサーバーPCからだけ
            if not self._admin():
                return self._no_admin()
            from quote import material_quote as mq
            hw = _hakudo_mod()
            cfg = mq.config().get("hakudo") or {}
            if _pp.endswith("/delete"):
                return self._send(200, hw.delete_account(cfg))
            try:
                b = self._secret_body()
            except ValueError as ex:
                return self._send(200, {"ok": False, "message": str(ex)})
            self._last_body = {"user": "(伏せ字)"}          # 操作ログにパスワードを残さない
            return self._send(200, hw.save_account(str(b.get("user") or ""), str(b.get("password") or ""), cfg))
        if urllib.parse.urlparse(self.path).path == "/api/ai/login":   # ログイン用のターミナルを開く(サーバーPCからだけ。2026-12-09)
            if not self._local():
                return self._send(403, {"error": "ログインの窓は、見積アプリが動いているPC(サーバーPC)からだけ開けます"})
            from quote import agent_runner as _ar
            return self._send(200, (lambda b: _ar.open_login(str(b.get("key") or ""), str(b.get("act") or "login")))(self._body()))
        if urllib.parse.urlparse(self.path).path == "/api/ai/order":   # 解析AIの優先順位と動作(サーバーPCからだけ。2026-12-22)
            if not self._admin():
                return self._no_admin()
            from quote import agent_runner as _ar, ai_order as _ao
            b = self._body()
            try:
                if any(k in b for k in ("order", "mode", "preread", "today", "num", "hold")):
                    _ao.save(b.get("order"), b.get("mode"), b.get("preread"), _ar.config(), b.get("today"), b.get("num"), b.get("hold"))
                if b.get("model"):
                    if b["model"] not in _ar.all_models():
                        raise ValueError("候補に無いモデルです")
                    _ar.set_model(str(b["model"]))
                    print(f"解析AI: OpenCode のモデルを {b['model']} にしました(次に始める解析から)")
            except ValueError as ex:
                return self._send(400, {"error": str(ex)})
            if "window" in b:                                 # 時間を決めて解析(予約・取り消し。2026-12-24)
                from quote import ai_window as _aw
                w = b["window"]
                try:
                    _aw.save(str(w.get("key") or ""), str(w.get("from") or ""), str(w.get("to") or ""), str(w.get("level") or "")) if isinstance(w, dict) else _aw.cancel()
                except ValueError as ex:
                    return self._send(400, {"error": str(ex)})
            if b.get("wake") in _ao.KEYS:
                _ar.wake(b["wake"])
            return self._send(200, {"order": _ar.order_view()})
        if urllib.parse.urlparse(self.path).path == "/api/ai/run":   # 「今すぐ解析」(サーバーPCからだけ。2026-12-22)
            if not self._admin():
                return self._no_admin()
            from quote import agent_runner as _ar
            b = self._body()
            r = _ar.run_now(str(b.get("key") or ""), "medium" if b.get("level") == "medium" else "low")
            return self._send(200, r)
        if urllib.parse.urlparse(self.path).path == "/api/agent/engine":   # 使うAIの切り替え(常駐モニター。このPCからだけ。2026-11-26)
            if not self._admin():
                return self._no_admin()
            from quote import agent_runner as _ar
            if str(self._body().get("use") or "") == "alt":
                print(f"常駐モニター: {_ar._alt_label()} で解析する が押されました")
                if not _ar.find_claude():
                    return self._send(200, {"ok": False, "message": f"{_ar._alt_label()} のコマンドが見つかりません(config/agent.yaml の {_ar._alt()}.command)"})
                if _ar.status(lite=True).get("running"):
                    return self._send(200, {"ok": False, "message": "今、解析AIが動いています。止めてから押してください"})
                threading.Thread(target=_ar.use_claude, args=("low", "常駐モニター"), daemon=True).start()   # 準備に数十秒かかるので裏で
                return self._send(200, {"ok": True, "message": f"{_ar._alt_label()} で解析を始めます(準備に数十秒かかります)"})
            return self._send(200, _ar.use_opencode("常駐モニター"))
        if urllib.parse.urlparse(self.path).path == "/api/server/input":   # 常駐モニターからターミナルへの入力(このPCからだけ。2026-11-16)
            if not self._admin():
                return self._no_admin()
            from quote import agent_runner as _ar
            text = str(self._body().get("text") or "").strip()[:200]
            if text:
                print(f"> {text}")
                _ar.answer(text)
            return self._send(200, {"ok": True})
        try:
            u = urllib.parse.urlparse(self.path)
            if u.path == "/api/buyq/import":            # 仕入先FAX一括解析(前の名前: 仕入れ見積もり一括入力): Excel・CSV は表を読む / PDF・FAX の画像は OCR(裏で)。2026-12-11
                return self._send(200, _buyq_import(self))
            if u.path == "/api/buyq/pick":              # 図面詳細: 原価に使う仕入れ見積を選ぶ(qid / "off" = 使わない / 空 = 自動)
                b = self._body()
                from quote import buy_quotes as bq
                bq.set_pick(str(b["id"]), (str(b.get("qid")) if b.get("qid") else None))
                print(f"仕入れ見積もり: {b['id']} の原価に使う見積を {'自動(一番安い)' if not b.get('qid') else ('使わない' if b.get('qid') == 'off' else b.get('qid'))} にしました")
                return self._send(200, {"ok": True, "recalc": _buyq_recalc([str(b["id"])])})
            if u.path == "/api/buyq/edit":              # 取り込んだ行を直す(図番の付け直し・範囲・この行は使わない)
                b = self._body()
                from quote import buy_quotes as bq
                r = (bq.save_edits([(str(b["qid"]), dict(b.get("fields") or {}))])[0] or [{}])[0]
                threading.Thread(target=lambda: _buyq_recalc(bq.pages_for([r])), daemon=True).start()   # 計算し直しは裏で(画面を待たせない)
                return self._send(200, {"ok": True, "row": r})
            if u.path == "/api/buyq/edit_many":         # まとめて直す(資料の仕入先・日付をまとめて / 選んだ行を使わない など)
                b = self._body()
                from quote import buy_quotes as bq
                if b.get("items"):                      # 「変更をまとめて保存」: 行ごとに違う中身を1回で
                    its = [(str(x["qid"]), dict(x.get("fields") or {})) for x in b["items"]]
                else:
                    its = [(str(x), dict(b.get("fields") or {})) for x in b.get("qids") or []]
                rows, learned = bq.save_edits(its)
                for x in learned:
                    print(f"仕入先FAX一括解析: 送り元「{x['sender']}」を「{x['supplier']}」として覚えました")
                if learned:                             # 会社が変わった行は、含む範囲も変わる
                    ns = {bq.nk(x["supplier"]) for x in learned}
                    rows = rows + [x for x in bq.all_quotes() if bq.nk(x.get("supplier")) in ns]
                threading.Thread(target=lambda: _buyq_recalc(bq.pages_for(rows)), daemon=True).start()
                return self._send(200, {"ok": True, "n": len(its), "learned": learned})
            if u.path in ("/api/buyq/format", "/api/buyq/reread"):      # フォーマットを覚える・選んだ資料の再取得(2026-12-26 ユーザー指示)
                from quote import access_log as _al7, buy_format as bf, buy_quotes as bq, ocr_proc
                b, who = self._body(), _al7.who(self._ip())
                try:
                    if u.path.endswith("reread"):
                        return self._send(200, bf.reread([str(x) for x in b.get("files") or []], bool(b.get("human")), who, _buyq_recalc))
                    do = b.get("do")
                    if do == "delete":
                        bf.delete(str(b["id"]))
                        return self._send(200, {"ok": True, "formats": bf.all_()})
                    if do == "save":
                        f = bf.save(b["fmt"], who)
                        print(f"仕入先FAX: 「{f['supplier']}」のフォーマット「{f['name']}」を保存しました")
                        return self._send(200, {"ok": True, "fmt": f, "formats": bf.all_()})
                    rel, pg = str(b["file"]), int(b.get("page") or 1)
                    if BUY_PDF.resolve() not in (BUY_PDF / rel).resolve().parents or not (BUY_PDF / rel).is_file():
                        return self._send(404, {"error": "資料が見つかりません"})
                    if do == "ai":
                        return self._send(200, {"ai": bf.ask_ai(rel, pg, str(b.get("supplier") or ""), b.get("taught") or [], b.get("fmt"))})
                    ocr = bf.page(rel, pg)
                    if do == "test":
                        return self._send(200, bf.read(ocr, bf.clean(b["fmt"])))
                    if b.get("id"):
                        return self._send(200, {"fmt": next((bf.here(ocr, x) for x in bf.all_() if x["id"] == b["id"]), None)})
                    fm = bf.pick(ocr, b.get("supplier"))[0]
                    d = bf.draft(ocr, b.get("taught") or [])
                    return self._send(200, {"draft": d, "use": bf.here(ocr, fm) if fm else None, "rot": ocr.get("rot") or 0, "ai": bf.ai_state(rel, pg)})
                except (ValueError, ocr_proc.Off) as ex:            # 列の決め忘れなど: 画面に理由を出すだけ
                    return self._send(400, {"error": str(ex)})
            if u.path == "/api/buyq/supplier_delete":   # 仕入先を一覧から消す / 元に戻す(undo)
                b = self._body()
                from quote import buy_quotes as bq
                r = bq.delete_supplier(str(b["name"]), bool(b.get("undo")))
                print(f"仕入れ見積もり: 仕入先「{b['name']}」を{'表示に戻しました' if b.get('undo') else '非表示にしました(マスターには残ります)'}")
                return self._send(200, r)
            if u.path == "/api/buyq/folder5":          # 【5】の資料をまとめて解析: 始める / 中断する(2026-12-23)
                from quote import access_log as _al5, buy5_batch
                who = _al5.who(self._ip())
                buy5_batch.start(who) if self._body().get("do") == "start" else buy5_batch.pause(who)
                return self._send(200, buy5_batch.view())
            if u.path == "/api/buyq/watch":            # 見るフォルダの設定(サーバーPCだけ)・今すぐ確認(2026-12-24 ユーザー指示)
                from quote import buy_watch
                b = self._body()
                if b.get("now"):
                    buy_watch.now()
                    return self._send(200, {**buy_watch.view(), "busy": True, "local": self._local()})
                if not self._local():
                    return self._send(403, {"error": "フォルダの設定は、サーバーPCの画面からだけ変えられます"})
                if b.get("pick"):
                    from quote import techs_export
                    return self._send(200, {"folder": techs_export.pick_folder(str(b.get("initial") or ""), "新しい資料が入るフォルダ(30分ごとに見ます)を選ぶ")})
                try:
                    return self._send(200, {**buy_watch.set_conf(b), "local": True})
                except ValueError as ex:                     # フォルダの打ち間違いなど: 画面に理由を出すだけ(ログに出さない)
                    return self._send(400, {"error": str(ex)})
            if u.path == "/api/buyq/csv":              # 見えている行を、仕入先ごと・客先ごとの CSV に(2026-12-24 ユーザー指示)
                from quote import buy_csv
                b = self._body()
                try:
                    nm, data = buy_csv.export(b.get("ids") or [], str(b.get("by") or "supplier"))
                except ValueError as ex:
                    return self._send(400, {"error": str(ex)})
                import base64
                return self._send(200, {"name": nm, "data": base64.b64encode(data).decode("ascii")})
            if u.path == "/api/buyq/to_quote":         # 仕入先の資料の図面のページを、自動見積もりに入れる(2026-12-24 ユーザー指示)
                from quote import access_log as _al6
                return self._send(200, _buyq_to_quote([(x["file"], x["page"]) for x in self._body().get("items") or []], _al6.who(self._ip()), self._pc()))
            if u.path in ("/api/buyq/suppliers_xlsx", "/api/buyq/suppliers_undo"):   # 仕入先の Excel入力(2026-12-23)。X-Apply が無い時は、変わる所を返すだけ
                from quote import buy_quotes as bq, supplier_excel as sx_
                self._last_body = {}
                try:
                  if u.path.endswith("undo"):
                    names, r = sx_.undo(), {"ok": True}
                    print("仕入れ見積もり: 仕入先の Excel入力を元に戻しました")
                  else:
                    n = int(self.headers.get("Content-Length") or 0)
                    if not 0 < n <= sx_.MAX_BYTES:
                        return self._send(200, {"error": "ファイルが空か、大きすぎます(10MBまで)"})
                    data = self.rfile.read(n)
                    if self.headers.get("X-Apply") != "1":
                        r = sx_.plan(data)
                        r.pop("_do")
                        return self._send(200, r)
                    r, names = sx_.apply(data)
                    print(f"仕入れ見積もり: 仕入先を Excel から入れました({len(names)}件)")
                except ValueError as ex:
                    return self._send(200, {"error": str(ex)})
                ks = {bq.nk(x) for x in names}
                rows = [x for x in bq.all_quotes() if bq.nk(x.get("supplier")) in ks]
                threading.Thread(target=lambda: _buyq_recalc(bq.pages_for(rows)), daemon=True).start()
                return self._send(200, r)
            if u.path == "/api/buyq/supplier":          # 仕入先ごとの含む範囲を直す
                b = self._body()
                from quote import buy_quotes as bq
                if b.get("add") and any(bq.nk(x["name"]) == bq.nk(b["name"]) for x in bq.supplier_table() if not x.get("new")):
                    return self._send(400, {"error": f"「{b['name']}」はもう一覧にあります"})
                r = bq.save_supplier(str(b["name"]), (str(b.get("new_name") or "").strip() or None),
                                     ([str(x) for x in b["aliases"]] if isinstance(b.get("aliases"), list) else None),
                                     (dict(b["scope"]) if isinstance(b.get("scope"), dict) else None),
                                     (str(b["note"]) if b.get("note") is not None else None), (str(b["code"]) if b.get("code") is not None else None),
                                     flags=(dict(b["flags"]) if isinstance(b.get("flags"), dict) else None), hidden=False if b.get("add") else None, exact=True)
                print(f"取引先一覧: 「{b['name']}」を保存しました(正式な名前 {r['name']}・正規化する言葉 {', '.join(r['aliases']) or 'なし'})")
                rows = [x for x in bq.all_quotes() if bq.nk(x.get("supplier")) == bq.nk(r["name"])]
                threading.Thread(target=lambda: _buyq_recalc(bq.pages_for(rows)), daemon=True).start()
                same = [x["name"] for x in bq.supplier_table(hidden=True) if r.get("code") and x.get("code") == r["code"] and x["name"] != r["name"]]
                return self._send(200, {"ok": True, "row": r, "kind": bq.scope_kind(r.get("scope")), "same_code": same})
            if u.path == "/api/upload":                 # 「取り込み」ボタン: PCで選んだPDFを受け取って 【1】見積もり前 に置く(1回1ファイル)
                return self._send(200, _save_upload(self))
            if u.path == "/api/purchase/fetch":       # 購入品(ミスミ → モノタロウ)の価格を今すぐ取る(材料候補の「価格を取得」。2026-11-02)
                b = self._body()
                from quote import purchase, material_quote as mq
                p = store.find(b["id"])
                if str(b.get("model") or "").strip():          # 人が型番を直して取り直す(2026-12-11)
                    with LOCK:
                        rec0 = store.load(p)
                        new = purchase._n(b["model"]).upper().replace(" ", "")
                        changed = new != purchase.info(rec0)["model"]
                        if changed:
                            purchase.set_model(rec0, str(b["model"]))
                            store.save(p, rec0)
                    if changed:
                        print(f"購入品の型番を人が直しました: {b['id']} → {b['model']}")
                res = purchase.research(store.load(p))           # ミスミ・モノタロウとのやりとり(数秒)は LOCK の外で
                with LOCK:
                    rec = store.load(p)
                    purchase.store_result(rec, res)
                    rec = est().apply(rec)
                    store.save(p, rec)
                purchase.index_put(rec, p.stem)
                return self._send(200, {"result": res, "material": mq.view(rec), "row": store.summary(rec, p)})
            if u.path == "/api/dup_mark":                # 一覧の「重複」をダブルクリック → 印だけ消す / 戻す。図面は消さない(2026-12-24 ユーザー指示)
                b = self._body()
                p = store.find(b["id"])
                if not p:
                    return self._send(404, {"error": "図面が見つかりません"})
                with LOCK:
                    rec = store.load(p)
                    from quote import input_pc
                    input_pc.mark_off(p.stem.rsplit("_p", 1)[0], bool(b.get("off", True)))
                    if rec.get("reuse"):
                        rec["reuse"]["mark_off"] = bool(b.get("off", True))
                        store.save(p, rec)
                return self._send(200, {"ok": True, "row": store.summary(rec, p)})
            if u.path == "/api/materials":              # 材料が2つ以上の図面: 一覧を直す / 値段を取る(2026-12-24 ユーザー指示)
                b = self._body()
                from quote import hakudo_auto, material_quote as mq, multi, shinx_auto, shinx_web
                p, msg = store.find(b["id"]), ""
                if b.get("parts") is not None:
                    with LOCK:
                        rec = store.load(p)
                        try:
                            n = len(multi.save(rec, b["parts"]))
                        except ValueError as ex:
                            return self._send(400, {"error": str(ex)})
                        store.save(p, est().apply(rec))
                    msg = f"材料を{n}つにしました" if n > 1 else "材料1つの図面に戻しました"
                if b.get("quote"):
                    out = []
                    if shinx_web.credential_status().get("found") and shinx_auto.settings()["delivery"]:
                        out.append("シンクス: " + shinx_auto.run_multi(p, est, LOCK, again=bool(b.get("again")))[1])
                    out.append("白銅: " + hakudo_auto.run_multi(p, est, LOCK, _hakudo_mod()))
                    msg = " / ".join(out)
                rec = store.load(p)
                return self._send(200, {"ok": True, "message": msg, "material": mq.view(rec), "row": store.summary(rec, p)})
            if u.path in ("/api/shinx/quote", "/api/shinx/reset"):      # 図面詳細のシンクスの欄: 条件を変えて取り直す / 図面から決めた条件に戻す(2026-12-22)
                b = self._body()
                from quote import material_quote as mq, shinx_auto
                try:
                    if u.path.endswith("reset"):
                        res, (rec, p) = {"ok": True}, shinx_auto.clear_pick(b["id"], est, LOCK)
                    else:
                        res, rec, p = shinx_auto.fetch(b["id"], b, est, LOCK)
                except ValueError as ex:
                    return self._send(400, {"error": str(ex)})
                return self._send(200, {"result": res, "material": mq.view(rec), "row": store.summary(rec, p)})
            if u.path == "/api/hakudo/quote":        # 白銅のWeb見積を裏で取る(2026-10-29)。白銅のページは開かない。白銅とのやりとり(数秒)はLOCKの外
                b = self._body()
                from quote import material_quote as mq
                hw = _hakudo_mod()
                p = store.find(b["id"])
                rec = store.load(p)
                sup = b.get("supplier") or "hakudo"
                ch = mq.choice(rec, sup)
                code, pc, size = b.get("code") or ch.get("code"), b.get("process_code") or ch.get("process_code"), b.get("size") or ch.get("size")
                qty = b.get("qty") if b.get("qty") not in (None, "") else ch.get("qty")
                res = hw.quote(code, pc, size, qty, mq.config().get(sup) or {}, delivery=b.get("delivery") or "")      # 白銅とのやりとり(数秒)。LOCK の外で
                with LOCK:
                    rec = store.load(p)
                    if not res.get("ok") and "接続できませんでした" not in str(res.get("error")):   # 取れなかった条件を履歴に(2026-11-16)
                        mq.note_fail(rec, sup, code, pc, size, qty, res.get("error"), "手動")
                        store.save(p, rec)
                    if res.get("ok"):
                        web = rec.setdefault("material_quote_web", {}).setdefault(sup, {})
                        items = web.setdefault("items", {})
                        items[hw.key(code, pc, size, qty)] = res
                        web["confirmed"] = hw.key(code, pc, size, qty)      # 取得できた条件 = 確定(画面で青)
                        if b.get("save_pick", True):                       # 取れた条件を人の値として残す(次に開いても同じ条件)
                            old = mq.choice(rec, sup)
                            mq.set_pick(rec, sup, {"code": code, "process_code": pc, "size": size, "qty": qty,
                                                    "note": b.get("note") if b.get("note") is not None else (((rec.get("material_pick") or {}).get(sup) or {}).get("note"))})
                        if b.get("analysis"):
                            res["learned"] = hw.learn(b["analysis"], {"code": res.get("code") or code, "process_code": pc})
                        try:
                            from quote import material_curves
                            material_curves.invalidate()
                        except Exception:  # noqa: BLE001
                            pass
                        if len(items) > 20:
                            for k in sorted(items, key=lambda k: items[k].get("at") or "")[:len(items) - 20]:
                                items.pop(k, None)
                        rec = est().apply(rec)
                        store.save(p, rec)
                return self._send(200, {"result": res, "material": mq.view(rec), "row": store.summary(rec, p)})
            b = self._body()
            if u.path.startswith(("/api/qform", "/api/quote/", "/api/customers", "/api/listx")):
                return self._qsheet("POST", u, {}, b)
            if u.path.startswith("/api/corr/"):
                return self._corr_post(u.path, b)
            if u.path in ("/api/stock/read", "/api/stock/save", "/api/stock/item", "/api/stock/use", "/api/stock/items/import"):      # 旋盤・材料在庫: Excel を画面へ / 保存して計算し直す(2026-12-25)
                import base64
                from quote import stock, stock_items
                try:
                    if u.path == "/api/stock/item":
                        return self._send(200, {"item": stock_items.put(str(b.get("key") or ""), b.get("vals") or {}, self._who())})
                    if u.path == "/api/stock/use":
                        r = next((x for x in _rows_cached("all") if x["id"] == b.get("id")), {})
                        return self._send(200, {"use": stock_items.use(str(b.get("id") or ""), str(b.get("state") or ""), r.get("bars"), self._who())})
                    if u.path == "/api/stock/items/import":
                        return self._send(200, stock_items.import_xlsx(base64.b64decode(b.get("data") or ""), self._who()))
                    if u.path == "/api/stock/read":
                        return self._send(200, stock.parse(base64.b64decode(b.get("data") or ""), b.get("cur") or {}))
                    with LOCK:
                        stock.save(b, self._who())
                        if isinstance(b.get("flags"), dict):
                            stock_items.flags(bool(b["flags"].get("top")), bool(b["flags"].get("calc")))
                        self._curves_reset()
                        n = 0 if b.get("recalc") is False else store.recalc_all(est())       # 「閉じる」→「はい」は保存だけ(2026-12-26)
                    return self._send(200, {"ok": True, "recalculated": n, "view": stock.view()})
                except ValueError as ex:
                    return self._send(400, {"error": str(ex)})
            from quote import corr_book
            kind0 = ""
            with LOCK:
                key = (u.path, json.dumps(b, sort_keys=True, ensure_ascii=False))
                if u.path in ONCE_PATHS:              # 二度押し: 同じ操作が3秒以内にもう一度来たら、実行せず前の結果を返す(2026-10-23)
                    hit = _RECENT.get(key)
                    if hit and time.time() - hit[0] < 3:
                        return self._send(200, dict(hit[1], duplicate=True))
                    orig = self._send

                    def _cap(code, body, ctype="application/json; charset=utf-8", _o=orig):
                        if code == 200 and isinstance(body, dict):
                            _RECENT[key] = (time.time(), body)
                        return _o(code, body, ctype)
                    self._send = _cap
                if u.path in TECHS_WATCH:                 # テックス入力済みの図面を人が直した → 印を変えて「テックス入力済みです」と知らせる(2026-10-29)
                    tids = [i for i in ([b["id"]] if b.get("id") else list(b.get("ids") or [])) if i]
                    tids = [i for i in tids if (store.load(store.find(i)) if store.find(i) else {}).get("techs_input")] if tids else []
                    if tids:
                        orig2 = self._send

                        def _tw(code, body, ctype="application/json; charset=utf-8", _o=orig2, _ids=tids):
                            if code == 200 and isinstance(body, dict) and _techs_changed(u.path, b, body):
                                store.mark_techs_edit(_ids)
                                body = dict(body, techs_warning=f"テックス入力済みです({len(_ids)} 件)。テックスの見積は変わらないので、必要ならテックス側も直してください")
                                if isinstance(body.get("row"), dict) and len(_ids) == 1:
                                    p2 = store.find(_ids[0])
                                    body["row"] = store.summary(store.load(p2), p2)
                            return _o(code, body, ctype)
                        self._send = _tw
                if u.path == "/api/market/edit":          # 仕入れ見積もりの書き直し(ユーザー値)。AI値は変えない
                    from quote import supplier_quotes as sq
                    d = _market_data()
                    f, pg, n = b["file"], int(b.get("page") or 1), b.get("n")
                    ai = {}
                    if b["target"] in ("record", "delete") and isinstance(n, int):
                        recs = [r for r in d["records"] if r.get("source_file") == f and int(r.get("page") or 1) == pg]
                        if 0 <= n < len(recs):
                            ai = {k: recs[n].get(k) for k in (b.get("fields") or {}) if k in recs[n]}
                    if b["target"] == "add" and not n:
                        used = {e.get("n") for e in sq.load_edits() if e.get("file") == f and int(e.get("page") or 1) == pg}
                        n = next(f"u{i}" for i in range(1, 999) if f"u{i}" not in used)
                    row = sq.add_edit(b["target"], f, pg, b.get("fields") or {}, n=n, ai=ai, note=b.get("note") or None)
                    return self._send(200, {"ok": True, "edit": row})
                if u.path == "/api/record":
                    p = store.find(b["id"])
                    rec = store.load(p)
                    for k, v in (b.get("patch") or {}).items():
                        if k not in EDITABLE:
                            continue
                        sec, key = EDITABLE[k]
                        if k in ("customer", "contact") and (v or None) != (rec.get(sec) or {}).get(key):   # 人が入れた客先・担当は「人の入力」として残す(AIが上書きしない。2026-11-11 / 担当 2026-12-20)
                            rec.setdefault("fact_edits", []).append({"at": datetime.now().isoformat(timespec="seconds"), "by": "user", "field": k,
                                                                     "label": "客先" if k == "customer" else "担当", "old": (rec.get(sec) or {}).get(key), "new": v or None})
                        rec.setdefault(sec, {})[key] = _num(v) if k in ("qty", "drawing_factor", "override") else (v or None)
                    if rec.get("adjust", {}).get("drawing_factor") in (None, 0):
                        rec["adjust"]["drawing_factor"] = 1.0
                    store.save(p, est().apply(rec))
                    if (b.get("patch") or {}).get("contact"):
                        from quote import quote_sheet as _qs
                        _qs.remember_contact(store.summary(store.load(p), p).get("customer"), b["patch"]["contact"])
                    return self._send(200, store.summary(store.load(p), p))
                if u.path in ("/api/list_edit", "/api/list_reset"):   # 一覧の直接入力と「戻す」(ユーザー 2026-10-23)
                    from quote import list_edit
                    p = store.find(b["id"])
                    rec = store.load(p)
                    msg = ""
                    try:
                        if u.path == "/api/list_reset":
                            list_edit.reset(rec)
                        else:
                            msg = list_edit.apply(est(), rec, b.get("field"), b.get("value"))
                    except ValueError as ex:
                        return self._send(400, {"error": str(ex)})
                    store.save(p, est().apply(rec))
                    return self._send(200, {"row": store.summary(store.load(p), p), "message": msg})
                if u.path == "/api/partial":              # 図面詳細の「原価」: 含む/含まない・社内/外注・分類ごとの値・売価から(2026-12-25)
                    from quote import partial, price_lock, pricing_edit
                    p = store.find(b["id"])
                    rec = store.load(p)
                    try:
                        msg = partial.edit(price_lock.estimator(est(), rec), rec, str(b.get("op") or ""), str(b.get("key") or ""), b.get("value"))
                    except ValueError as ex:
                        return self._send(400, {"error": str(ex) if not str(ex).startswith("could not convert") else "数字を入れてください"})
                    store.save(p, est().apply(rec))
                    rec = store.load(p)
                    return self._send(200, {"row": store.summary(rec, p), "view": pricing_edit.view(est(), rec), "message": msg})
                if u.path == "/api/pricing/preview":     # 保存せずに、変えた値で計算だけする
                    from quote import pricing_edit
                    e = est()
                    if b.get("global"):                    # 全体のルールの変更も、保存前にこの図面で試せるように
                        g = b["global"]
                        e.rules = {**e.rules, "charge_rates": {**e.rules["charge_rates"], **{k: float(v) for k, v in (g.get("charge_rates") or {}).items() if v not in (None, "")}}}
                        if g.get("sell_factor") not in (None, ""):
                            e.rules["sell_factor"] = float(g["sell_factor"])
                        if g.get("margin_rate") not in (None, ""):
                            e.corr = {**(e.corr or {}), "margin_rate": float(g["margin_rate"])}
                        gc = g.get("corrections") or {}
                        if gc:
                            c = {**(e.corr or {})}
                            if gc.get("global") not in (None, ""):
                                c["global"] = float(gc["global"])
                            for grp in ("by_customer", "by_process", "by_material"):
                                c[grp] = {**(c.get(grp) or {}), **{k: float(v) for k, v in (gc.get(grp) or {}).items() if k and v not in (None, "")}}
                            e.corr = c
                    rec = store.load(store.find(b["id"]))
                    return self._send(200, pricing_edit.view(e, rec, pricing_edit.clean_adjust(b.get("adjust") or {})))
                if u.path in ("/api/pricing/unit", "/api/pricing/unit_lock"):
                    # 図面詳細の「1か所の時間」をこの図面だけ変える(2026-12-21) / この図面をロック(2026-12-22 src/quote/price_lock.py)。ユーザー指示
                    from quote import price_lock, pricing_edit
                    p = store.find(b["id"])
                    rec = store.load(p)
                    adj = rec.setdefault("adjust", {})
                    now = __import__("datetime").datetime.now().isoformat(timespec="seconds")
                    if u.path == "/api/pricing/unit":
                        um = dict(adj.get("unit_minutes") or {})
                        vk, v = str(b.get("vkey") or ""), b.get("value")
                        if not vk:
                            return self._send(400, {"error": "工程の種類がありません"})
                        what, hist_old = "unit_minutes", {vk: um.get(vk)}
                        if v in (None, ""):
                            um.pop(vk, None)
                        else:
                            um[vk] = float(v)
                        hist_new = {vk: um.get(vk)}
                        if um:
                            adj["unit_minutes"] = um
                        else:
                            adj.pop("unit_minutes", None)
                        lk = price_lock.of(rec)
                        if lk and vk in (lk.get("keys") or []):   # 人が決めた値になったので、ロックを外しても残す
                            adj["unit_lock"] = {**lk, "keys": [k for k in lk["keys"] if k != vk]}
                        rec = est().apply(rec)
                    elif b.get("lock"):
                        what, hist_old, hist_new = "unit_lock", None, True
                        rec = est().apply(rec)             # 画面に出ている今の値で留める
                        price_lock.lock(est(), rec)
                    else:
                        what, hist_old, hist_new = "unit_lock", True, None
                        price_lock.unlock(rec)
                        rec = est().apply(rec)
                    rec.setdefault("adjust_history", []).append({"at": now, "by": "user", "fields": [what], "old": {what: hist_old}, "new": {what: hist_new}})
                    store.save(p, rec)
                    rec = store.load(p)
                    return self._send(200, {"row": store.summary(rec, p), "view": pricing_edit.view(est(), rec)})
                if u.path == "/api/pricing/save":
                    from quote import pricing_edit
                    p = store.find(b["id"])
                    rec = store.load(p)
                    note = b.get("note") or None
                    changed = pricing_edit.save_drawing(rec, b.get("adjust") or {}, b.get("sourcing"), note)
                    changed += pricing_edit.save_actual(rec, b.get("actual_result"))
                    store.save(p, est().apply(rec))
                    done, n = [], 0
                    if b.get("global"):
                        corr_book.ensure()
                        done = pricing_edit.save_global(b["global"], note)
                        corr_book.note("図面詳細から", self._who())
                        if done:
                            n = store.recalc_all(est())
                    rec = store.load(p)
                    return self._send(200, {"changed": changed, "global": done, "recalculated": n,
                                            "row": store.summary(rec, p), "view": pricing_edit.view(est(), rec)})
                if u.path == "/api/facts":
                    from quote import facts
                    p = store.find(b["id"])
                    rec = store.load(p)
                    changes = facts.apply_patch(rec, b.get("patch") or {}, by=b.get("by") or "user",
                                                note=b.get("note") or None, resolved=b.get("resolved") or [])
                    if changes:
                        store.record_human(rec["id"], changes)      # 人の値を守る記録(AIが後で書き換えても戻せるように)
                        store.reconcile_human(rec)
                        store.save(p, est().apply(rec))
                    return self._send(200, {"changes": changes, "row": store.summary(store.load(p), p)})
                if u.path == "/api/material_fit":        # 材料タブの「この補正を使う」: 材質ごとの 倍率・定額・最低額(2026-10-30)
                    c = yaml.safe_load((CONFIG / "corrections.yaml").read_text(encoding="utf-8")) or {}
                    g = b["grade"]
                    for k, key in (("k", "by_material"), ("fixed", "by_material_fixed"), ("min", "by_material_min")):
                        d = dict(c.get(key) or {})
                        v = b.get(k)
                        if v in (None, "") or (k == "k" and float(v) == 1.0) or (k != "k" and float(v) == 0):
                            d.pop(g, None)
                        else:
                            d[g] = round(float(v), 3) if k == "k" else int(round(float(v)))
                        c[key] = d
                    b, kind0 = c, f"材料タブ({g})"
                    u = u._replace(path="/api/corrections")
                if u.path == "/api/process_times":        # 加工工程の時間・段取りの数え方を保存して全件を計算し直す(2026-12-20)
                    from quote import process_times
                    corr_book.ensure()
                    done = process_times.save(b)
                    corr_book.note("加工の時間", self._who())
                    n = store.recalc_all(est()) if b.get("recalc", True) else 0   # ここは LOCK の中(補正値の保存と一緒の時は、あとの補正値の保存で計算し直す)
                    print(f"加工工程の時間を変えました({len(done)}件): " + " / ".join(done[:8]) + (" …" if len(done) > 8 else ""))
                    return self._send(200, {"ok": True, "changes": done, "recalculated": n})
                if u.path == "/api/corrections":           # 補正値の保存(前の画面・材料タブから)。履歴に残す(2026-12-25)
                    cur = corr_book.current()
                    corr_book.apply({"corr": {**cur["corr"], **{k: v for k, v in b.items() if k != "updated"}}, "ptimes": cur["ptimes"]}, kind0 or "保存", self._who())
                    self._curves_reset()
                    return self._send(200, {"ok": True, "recalculated": store.recalc_all(est())})
                if u.path == "/api/actual":
                    from quote import actuals
                    p = store.find(b["id"])
                    rec = store.load(p)
                    if b.get("actual"):
                        rec["actual"] = actuals.to_store(b["actual"])
                    else:
                        rec.pop("actual", None)
                    store.save(p, rec)
                    return self._send(200, {"ok": True, "compare": actuals.compare(est(), rec)})
                if u.path == "/api/actuals/export":
                    from quote import actuals
                    recs = [r for sc in ("work", "done") for _, r in store.load_many(store.iter_json(sc), cached=True)]
                    infl = (yaml.safe_load((ROOT / "calibration" / "settings.yaml").read_text(encoding="utf-8")) or {}).get("inflation", {})
                    out = actuals.export_for_ai(est(), recs, infl, ROOT / "calibration")
                    return self._send(200, {"path": str(out.relative_to(ROOT))})
                if u.path == "/api/refresh":              # 「一覧の更新」ボタンは 2026-12-23 に廃止(全部自動)。開いたままの古い画面から押された時だけ来る
                    return self._send(200, {"started": False, "message": "一覧の更新は自動になりました。画面を再読み込み(F5)すると新しい画面になります"})
                if u.path == "/api/recalc":
                    from quote import archive
                    return self._send(200, {"recalculated": store.recalc_all(est()), "archive": archive.recalc(est(), force=True, limit=10**9)})
                if u.path == "/api/ingest":
                    return self._send(200, ingest_and_start("取り込み"))
                if u.path == "/api/techs/config":
                    from quote import techs_export
                    return self._send(200, techs_export.save_config(b))
                if u.path == "/api/techs/pick":           # 保存先をエクスプローラー(フォルダ選択)で選ぶ
                    from quote import techs_export
                    d = techs_export.pick_folder(b.get("initial") or techs_export.config().get("output_dir") or "")
                    return self._send(200, {"folder": d})
                if u.path == "/api/techs/check":          # 事前確認: テックスの材質一覧に無い材質(人に選んでもらう)
                    from quote import techs_export
                    recs = [store.load(store.find(i)) for i in b.get("ids") or []]
                    cfg = techs_export.config()
                    return self._send(200, {"unresolved": techs_export.unresolved(recs, cfg),
                                            "materials": [{"code": c, "name": n} for c, n in techs_export.techs_materials(cfg)],
                                            "image": bool(techs_export.material_image(cfg))})
                if u.path == "/api/techs/export":         # 「自動入力の準備」: チェックした図面 → テックス入力用 JSON
                    from quote import techs_export
                    recs = [store.load(store.find(i)) for i in b.get("ids") or []]
                    if not recs:
                        return self._send(400, {"error": "図面が選ばれていません"})
                    if b.get("grades"):                   # 人が選んだ材質の置き換えを覚えてから作る
                        techs_export.remember_grades(b["grades"])
                    left = techs_export.unresolved(recs)
                    if left:
                        return self._send(400, {"error": "テックスの一覧に無い材質があります: " + ", ".join(x["grade"] for x in left), "unresolved": left})
                    res = techs_export.export(recs, label=b.get("label") or "")
                    if techs_export.config().get("open_folder"):
                        try:
                            techs_export.open_folder(res["folder"])
                        except Exception as ex:  # noqa: BLE001
                            res["warnings"].append(f"フォルダを開けませんでした: {ex}")
                    return self._send(200, res)
                if u.path == "/api/techs/run":            # 「自動入力」(2026-10-29): キャッシュの JSON をテックス入力の exe に渡して入力させる
                    from quote import techs_export
                    ids = [i for i in b.get("ids") or [] if store.find(i)]
                    recs = [store.load(store.find(i)) for i in ids]
                    if not recs:
                        return self._send(400, {"error": "図面が選ばれていません"})
                    if b.get("grades"):
                        techs_export.remember_grades(b["grades"])
                    left = techs_export.unresolved(recs)
                    if left:
                        return self._send(400, {"error": "テックスの一覧に無い材質があります: " + ", ".join(x["grade"] for x in left), "unresolved": left})
                    try:                                   # どのPCでも同じ: ジョブを作り、ブラウザが techsinput:// で押したPCの exe を起動する
                        job = techs_export.create_job(recs, ids, label=b.get("label") or "", client=self.client_address[0],
                                                      on_done=store.mark_techs_done)
                    except ValueError as ex:
                        return self._send(400, {"error": str(ex)})
                    res = {"job": job["job"], "rows": job["rows"], "warnings": job["warnings"], "mode": "protocol"}
                    from quote import access_log
                    access_log.action(self.client_address[0], "自動入力(テックス)を開始", ids)
                    return self._send(200, res)
                if u.path == "/api/techs/job_result":     # exe(どのPCでも)からの結果。全行入った時だけ「テックス入力済み」
                    from quote import techs_export
                    r = techs_export.job_result(b.get("job") or "", b)
                    if r.get("state") == "ok" and not r.get("duplicate"):
                        from quote import access_log
                        access_log.action(self.client_address[0], f"自動入力(テックス)完了 {b.get('pc') or ''}", [])
                    return self._send(404 if r.get("error") else 200, r)
                if u.path == "/api/matq/qty":             # 数量を変える前: 白銅・シンクスを取り直すか(update が無ければ、聞くかどうかだけ返す。2026-12-24 ユーザー指示)
                    from quote import qty_requote
                    p = store.find(b["id"])
                    if not p:
                        return self._send(404, {"error": "図面が見つかりません"})
                    rec = store.load(p)
                    if "update" not in b:
                        return self._send(200, qty_requote.plan(rec, b.get("new")))
                    qty_requote.put(rec, b.get("new"), bool(b["update"]))
                    store.save(p, rec)
                    return self._send(200, {"ok": True})
                if u.path == "/api/matq/go":              # 数量を保存した後: 裏の見積をすぐ始める
                    from quote import hakudo_auto, shinx_auto
                    hakudo_auto._WAKE.set()
                    shinx_auto._WAKE.set()
                    return self._send(200, {"ok": True})
                if u.path == "/api/dim_ok":               # 一覧のサイズの「寸法確認」をダブルクリック → 確かめた(2026-12-23)
                    from quote import access_log, dimcheck
                    p = store.find(b["id"])
                    rec = store.load(p)                   # ここはもう LOCK の中
                    dimcheck.set_ok(rec, bool(b.get("ok", True)), access_log.who(self._ip()))
                    store.save(p, rec)
                    return self._send(200, {"row": store.summary(rec, p)})
                if u.path == "/api/material_source":      # 一覧の「白」アイコン: この図面の材料費を 白銅の見積 ⇔ 前からの値(人の値、無ければ解析結果) で切り替え
                    row = store.set_material_source(b["id"], b.get("source"), est(), supplier=b.get("supplier"), clear_user=bool(b.get("clear_user")))
                    return self._send(200, {"row": row})
                if u.path == "/api/techs/hello":          # exe の登録の知らせ(このPCは自動入力が使える)
                    from quote import techs_export
                    techs_export.note_client(self.client_address[0], b.get("pc") or "", "登録", b.get("reg_version"))
                    return self._send(200, {"ok": True})
                if u.path == "/api/hakudo/auto_resume":   # 一覧の「白銅再開」: 同じエラー3回で止めた自動見積を再開
                    from quote import hakudo_auto
                    from quote import shinx_auto
                    if shinx_auto._ST["hold"]:
                        shinx_auto.resume()
                    return self._send(200, hakudo_auto.resume() if hakudo_auto._STATE["hold"] or not b.get("only_held") else {"ok": True})
                if u.path == "/api/techs/clear":          # テックス入力済みの印を消す(印をダブルクリック。2026-10-29)
                    n = store.clear_techs(b.get("ids") or ([b["id"]] if b.get("id") else []))
                    p = store.find(b["id"]) if b.get("id") else None
                    return self._send(200, {"cleared": n, **({"row": store.summary(store.load(p), p)} if p else {})})
                if u.path == "/api/open_original":        # 図面詳細の図面をダブルクリック: 原本PDFを Windows の既定のアプリで開く(2026-10-29)
                    p = store.find(b["id"])
                    if not p:
                        return self._send(404, {"error": "図面が見つかりません"})
                    orig = sorted((p.parent / "_original").glob("*.pdf")) if (p.parent / "_original").is_dir() else []
                    target = orig[0] if len(orig) == 1 else p.with_suffix(".pdf")
                    if not target.exists():
                        return self._send(404, {"error": f"原本が見つかりません: {target.name}"})
                    from quote import techs_export
                    if techs_export.is_local_client(self.client_address[0]) and sys.platform == "win32":
                        os.startfile(str(target))          # noqa: S606  このPCの既定のアプリ(Acrobat 等)で開く
                        return self._send(200, {"opened": target.name})
                    base = DONE if DONE in p.parents else WORK            # 他のPCのブラウザからは、ブラウザで開く
                    return self._send(200, {"url": f"/{'done' if base == DONE else 'work'}/" + urllib.parse.quote(target.relative_to(base).as_posix())})
                if u.path == "/api/agent/restart":        # モデルを切り替えて起動し直す(進捗ページ)
                    from quote import agent_runner
                    return self._send(200, agent_runner.restart(b.get("model") or None, variant=b.get("variant")))
                if u.path == "/api/agent/models_check":   # モデル一覧を今すぐ確かめる(ふだんはアプリが1日1回。2026-11-19)
                    from quote import model_watch
                    return self._send(200, model_watch.check(force=True, by="ボタン"))
                if u.path == "/api/agent/models_seen":    # モデル一覧の変化のお知らせを「見た」にする
                    from quote import model_watch
                    return self._send(200, model_watch.mark_seen())
                if u.path == "/api/agent/stop":           # 図面解析を止める
                    from quote import agent_runner
                    return self._send(200, agent_runner.stop(b.get("by") or "ボタン"))
                if u.path == "/api/agent/run":            # 「図面解析」ボタン(【1】にPDFがあれば先に取り込む)
                    from quote import agent_runner
                    from quote.ingest import ingest_all
                    ingest_all()
                    todo = store.todo_pages()             # 優先 → 取り込みが古い順
                    if not todo and not b.get("force"):
                        return self._send(200, {"started": False, "message": "読み取り待ち(TODO)の図面はありません"})
                    return self._send(200, agent_runner.start(b.get("reason") or "ボタンから", todo))
                if u.path == "/api/ai_adopt":              # 読取内容の「解析反映」「一括解析反映」: 人の値とAIの値が違う所でAIの値を採る
                    r = store.adopt_ai(b.get("id") or "", b.get("keys") or None)
                    p = r["path"]
                    store.save(p, est().apply(store.load(p)))
                    return self._send(200, {"changes": r["changes"], "row": store.summary(store.load(p), p)})
                if u.path == "/api/reanalyze":           # 図面詳細の「再解析」: コメント付きで【2】へ戻し、優先して読み直させる
                    from quote import agent_runner
                    r = store.request_reanalyze(b.get("id") or "", b.get("comment") or "")
                    from quote import access_log
                    access_log.action(self.client_address[0], "再解析に戻した(図面詳細)", [b.get("id") or ""], b.get("comment") or "")
                    ag = None if agent_runner.status(lite=True).get("running") else agent_runner.start("再解析(ユーザーのコメント付き)", [b["id"]])
                    return self._send(200, {**r, "agent": ag, "message": "【2】に戻して再解析を頼みました" + ("(今の解析が終わった後に優先して読みます)" if ag is None else "")})
                if u.path == "/api/ui":                    # 設定 → 一括修正で直せる項目を保存
                    keep = [str(k) for k in b.get("bulk_fields") or []]
                    (CONFIG / "ui.yaml").write_text("# 見積アプリの画面の設定(設定 → 一括修正 で変えられる)\n"
                                                    "# bulk_fields: 一覧の「一括修正」で直せる項目。status = 状態、ほかは図面詳細の項目のキー\n"
                                                    + yaml.safe_dump({"bulk_fields": keep}, allow_unicode=True, sort_keys=False), encoding="utf-8")
                    return self._send(200, {"bulk_fields": keep})
                if u.path == "/api/bulk":                  # 一覧でチェックした図面をまとめて直す
                    ids, mine = b.get("ids") or [], []
                    if b.get("status") == "RESTORE":        # ほかの人がまた入れたので、もう戻っている図面 → この人の一覧に出すだけ(2026-12-25)
                        from quote import input_pc
                        from quote.paths import ARCHIVE as _AR
                        for i in ids:
                            pp = store.find(i)
                            if pp and _AR not in pp.parents and input_pc.unshelve(i, self._pc()):
                                mine.append(i)
                    rest = [i for i in ids if i not in mine]
                    r = store.bulk_edit(rest, b.get("patch") or {}, b.get("status") or None, b.get("comment") or "", b.get("note") or "", est()) if rest or not mine else {"done": [], "reanalyze": [], "errors": []}
                    r["done"] = mine + r["done"]
                    if (b.get("patch") or {}).get("contact") and r.get("done"):
                        from quote import quote_sheet as _qs
                        for i in r["done"][-1:]:                      # 最後に直した図面の客先で「最後に使った担当」を覚える
                            pp = store.find(i)
                            if pp:
                                _qs.remember_contact(store.summary(store.load(pp), pp).get("customer"), b["patch"]["contact"])
                    from quote import access_log, input_pc
                    if b.get("status") and r["done"]:
                        input_pc.act(r["done"], b["status"], self._pc())
                    if r["reanalyze"]:
                        access_log.action(self.client_address[0], "再解析に戻した(一括修正でTODO)", r["reanalyze"], b.get("comment") or "")
                    if (b.get("status") or "") not in ("", "TODO") and r["done"]:
                        access_log.action(self.client_address[0], f"状態を{b.get('status')}にした(一括修正)", r["done"])
                    if b.get("patch") and r["done"]:
                        access_log.action(self.client_address[0], "一括修正(" + "・".join(b["patch"].keys()) + ")", r["done"])
                    if r["reanalyze"]:
                        from quote import agent_runner
                        if not agent_runner.status(lite=True).get("running"):
                            agent_runner.start("一括修正でTODOに戻した図面", r["reanalyze"])
                    return self._send(200, r)
                if u.path == "/api/priority":             # TODO に「優先」を付ける/外す。今の解析は止めず、次のページから優先して読む
                    n = store.set_priority(b.get("ids") or [], bool(b.get("on", True)))
                    return self._send(200, {"changed": n, "queue": store.write_priority_queue()})
                if u.path == "/api/move_done":            # 解析済みのページを【3】へ(TODO だけ【2】に残す)
                    from quote import agent_runner
                    if agent_runner.status().get("running"):
                        return self._send(200, {"moved": [], "message": "図面解析の作業中は動かしません(終われば自動で移ります)"})
                    return self._send(200, {"moved": store.move_done_folders()})
                if u.path == "/api/material_pick":       # 図面詳細の「材料候補」で人が直した値(AIは触らない)
                    from quote import material_quote as mq
                    p = store.find(b["id"])
                    rec = store.load(p)
                    mq.set_pick(rec, b.get("supplier") or "hakudo", b.get("pick") or {})
                    rec = est().apply(rec)                # 材料が変わると、使うWeb見積も変わる
                    store.save(p, rec)
                    return self._send(200, {"choice": mq.choice(rec, b.get("supplier") or "hakudo")})
            return self._send(404, {"error": "not found"})
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            return None    # ブラウザ側が先に切った。害は無い
        except Exception as ex:  # noqa: BLE001
            traceback.print_exc()
            return self._send(500, {"error": str(ex)})


UPLOAD_MAX = 300 * 1024 * 1024


_BUYQ_JOBS: list = []                            # 仕入れ見積もりの取り込み(OCR は裏で)の状況


def _buyq_recalc(page_ids) -> int:
    """仕入れ見積もりが変わった図面を計算し直す"""
    n = 0
    for pid in page_ids or []:
        try:
            p = store.find(pid)
            if not p:
                continue
            with LOCK:
                rec = est().apply(store.load(p))
                store.save(p, rec)
            n += 1
        except Exception as ex:  # noqa: BLE001
            print(f"仕入れ見積もり: {pid} を計算し直せませんでした: {ex}")
    return n


def _buyq_import(h) -> dict:
    from quote import buy_quotes as bq
    name = Path(urllib.parse.unquote(h.headers.get("X-Filename") or "").replace("\\", "/")).name.strip()
    sup = urllib.parse.unquote(h.headers.get("X-Supplier") or "").strip()
    date = bq._date(urllib.parse.unquote(h.headers.get("X-Date") or "")) or ""
    ext = Path(name).suffix.lower()
    n = int(h.headers.get("Content-Length") or 0)
    if n <= 0 or n > UPLOAD_MAX:
        raise ValueError(f"ファイルの大きさが不正です({n} バイト)")
    data = h.rfile.read(n)
    if ext in (".xlsx", ".xlsm", ".csv"):
        sha = bq.file_sha(data)
        if sha in bq.imported_sha():
            return {"ok": True, "dup": True, "message": f"同じ表をもう取り込んでいます({bq.imported_sha()[sha]})。入れ直しません"}
        rows = bq.parse_table(name, data, sup, date)
        if not rows:
            raise ValueError("表に「図番」と「単価(または金額)」の見出しが見つかりませんでした(1〜10行目)")
        rel = bq.save_doc(name, data)            # 元の表も 【5】\取込\年月 に置く(価格のクリックで開く)
        rows = [{**r, "file": rel, "page": None, "sha": sha} for r in rows]
        saved = bq.add_rows(rows, "Excel・CSV")
        pages = bq.pages_for(saved)
        review = [r for r in saved if bq.dno_key(r.get("drawing_no")) not in bq.known_drawings()]
        print(f"仕入先FAX一括解析: {name} から {len(saved)} 行(図面と一致 {len(saved) - len(review)} 行・要確認 {len(review)} 行)")
        threading.Thread(target=_buyq_recalc, args=(pages,), daemon=True).start()
        return {"ok": True, "added": len(saved), "matched": len(saved) - len(review), "review": len(review), "pages": len(pages)}
    from quote.to_pdf import IMAGE_EXT
    if ext not in (".pdf", *IMAGE_EXT):
        raise ValueError("Excel(.xlsx)・CSV・PDF・画像(FAX の TIFF・PNG・JPG)を選んでください")
    if ext == ".pdf" and not data.startswith(b"%PDF"):
        raise ValueError(f"PDF ではありません: {name}")
    sha = bq.file_sha(data)
    have = bq.imported_sha().get(sha) or next((j["file"] for j in _BUYQ_JOBS if j.get("sha") == sha and j.get("status") != "読めませんでした"), None)
    if have:                                     # 同じ資料(中身が1バイトも違わない)はもう取り込み済み → 読まない(2026-12-11 何千枚も入れる時の二重取り込み防止)
        return {"ok": True, "dup": True, "file": have, "message": f"同じ資料をもう取り込んでいます({have})。読み直しません"}
    rel = bq.save_doc(name, data)
    job = {"file": rel, "name": name, "sha": sha, "sup": sup, "date": date, "status": "待ち", "at": datetime.now().isoformat(timespec="seconds")}
    _BUYQ_JOBS.append(job)
    _BUYQ_Q.put(job)
    from quote import buy_draw
    buy_draw.wake()
    _buyq_worker_start()
    waiting = sum(1 for j in _BUYQ_JOBS if j["status"] in ("待ち", "OCR中"))
    return {"ok": True, "ocr": True, "file": rel, "waiting": waiting,
            "message": f"資料を【5】仕入れ見積もり\\取込 に置きました。順番に OCR で読みます(待ち {waiting} 件)"}


import queue as _queue
_BUYQ_Q: "_queue.Queue" = _queue.Queue()
_BUYQ_WORKER = {"t": None}


def _buyq_requeue() -> None:
    """画面から入れた資料を読み終わる前にアプリが起動し直した時、続きを読む(前は、そのまま読まれずに残っていた。2026-12-24)"""
    from quote import buy5_batch, buy_quotes as bq
    try:
        time.sleep(100)
        buy5_batch.scan()
        busy = {j["file"] for j in _BUYQ_JOBS}
        have = {q.get("file") for q in bq._load_store()}
        ks = [k for k in sorted(buy5_batch.unread(have)) if k.startswith(bq.IMPORT_DIR_NAME + "/") and k not in busy and k not in bq._CACHE["dup"]]
        for k in ks:
            job = {"file": k, "name": Path(k).name, "sha": bq.file_sha((bq.BUY / k).read_bytes()), "sup": "", "date": "", "status": "待ち", "at": datetime.now().isoformat(timespec="seconds")}
            _BUYQ_JOBS.append(job)
            _BUYQ_Q.put(job)
        if ks:
            print(f"仕入先FAX一括解析: 前に読み終わっていなかった資料 {len(ks)} 件の続きを読みます")
            _buyq_worker_start()
    except Exception as ex:  # noqa: BLE001
        print(f"[!] 読み終わっていない資料の続きを始められませんでした(アプリの修正が必要): {type(ex).__name__}: {ex}")


def _buyq_worker_start() -> None:
    """OCR は1件ずつ順番に(何千枚も一度に入れても、同時に動くのは1つだけ。2026-12-11)"""
    t = _BUYQ_WORKER["t"]
    if t and t.is_alive():
        return
    t = threading.Thread(target=_buyq_worker, daemon=True)
    _BUYQ_WORKER["t"] = t
    t.start()


def _buyq_worker() -> None:
    from quote import buy_quotes as bq
    while True:
        job = _BUYQ_Q.get()
        job["status"] = "OCR中"
        try:
            from quote import ocr_proc                       # OCR は別のプログラムで(部品が落ちても見積アプリは落ちない。2026-12-24)
            rows = ocr_proc.call("buy", timeout=3600, rel=job["file"], sup=job.get("sup") or "", date=job.get("date") or "", name=job.get("name") or "", sha=job.get("sha") or "")
            ok = [r for r in rows if r.get("unit_price")]
            saved = bq.add_rows(rows, "PDF・FAX(OCR)")
            known = bq.known_drawings()
            matched = [r for r in saved if r.get("unit_price") and bq.dno_key(r.get("drawing_no")) in known]
            job.update(status="済み", rows=len(ok), matched=len(matched), review=len(saved) - len(matched))
            left = _BUYQ_Q.qsize()
            print(f"仕入先FAX一括解析: {job['name']} を OCR で読みました。明細 {len(ok)} 行(図面と一致 {len(matched)} 行・要確認 {len(saved) - len(matched)} 行)" + (f" ・ 残り {left} 件" if left else ""))
            _buyq_recalc(bq.pages_for(matched))
        except Exception as ex:  # noqa: BLE001
            job.update(status="読めませんでした", error=str(ex)[:200])
            print(f"仕入先FAX一括解析: {job['name']} を読めませんでした: {type(ex).__name__}: {ex}")
        finally:
            _BUYQ_Q.task_done()
        while len(_BUYQ_JOBS) > 5000:             # 状況の一覧は新しい5000件まで
            _BUYQ_JOBS.pop(0)


def _save_upload(h) -> dict:
    """ブラウザから送られたPDFを 【1】見積もり前 に保存する。同じ名前があれば _2, _3 … を付ける(上書きしない)。"""
    from quote.paths import INBOX
    name = urllib.parse.unquote(h.headers.get("X-Filename") or "")
    name = Path(name.replace("\\", "/")).name.strip()
    ext = Path(name).suffix.lower()                    # PDF・ZIP・画像(2026-11-11 ZIP は解凍、画像は PDF に変えて取り込む)
    from quote.ingest import IMAGE_EXT
    if ext not in (".pdf", ".zip", *IMAGE_EXT) or name.startswith("."):
        raise ValueError(f"PDF・ZIP・画像だけ取り込めます: {name or '(名前なし)'}")
    n = int(h.headers.get("Content-Length") or 0)
    if n <= 0 or n > UPLOAD_MAX * (4 if ext == ".zip" else 1):
        raise ValueError(f"ファイルの大きさが不正です({n} バイト)")
    t0 = time.time()
    h.connection.settimeout(120)                       # VPN などで途中から届かなくなった時に、待ち続けない(2026-12-24)
    try:
        data = h.rfile.read(n)
    except (TimeoutError, OSError) as ex:
        h.close_connection = True
        print(f"図面の受け取りが途中で切れました: {name} {n / 1e6:.1f}MB {h.client_address[0]} {time.time() - t0:.0f}秒 {type(ex).__name__}")
        raise ValueError(f"{name} が最後まで届きませんでした。通信(VPN)が切れていないか確かめて、もう一度入れてください") from None
    if len(data) < n:
        print(f"図面の受け取りが途中で切れました: {name} {len(data) / 1e6:.1f} / {n / 1e6:.1f}MB {h.client_address[0]}")
        raise ValueError(f"{name} が最後まで届きませんでした。もう一度入れてください")
    if time.time() - t0 > 5:
        print(f"図面を受け取りました: {name} {n / 1e6:.1f}MB {h.client_address[0]} {time.time() - t0:.0f}秒")
    if ext == ".pdf" and not data.startswith(b"%PDF"):
        raise ValueError(f"PDF ではありません: {name}")
    if ext == ".zip" and not data.startswith(b"PK"):
        raise ValueError(f"ZIP ではありません: {name}")
    # フォルダで登録(2026-11-06): X-Relpath = 選んだフォルダからの相対フォルダ(例 "客先P/LID BATT")。
    #   【1】見積もり前 の下に同じ形で置く → サブフォルダ名が一覧の「分類」になる
    rel = urllib.parse.unquote(h.headers.get("X-Relpath") or "").replace("\\", "/")
    segs = [re.sub(r'[<>:"|?*\x00-\x1f]', "_", x).strip().rstrip(".") for x in rel.split("/")]
    segs = [x for x in segs if x and x not in (".", "..")][:6]
    folder = INBOX.joinpath(*segs) if segs else INBOX
    folder.mkdir(parents=True, exist_ok=True)
    dest, i = folder / name, 2
    while dest.exists():
        dest = folder / f"{Path(name).stem}_{i}{Path(name).suffix}"
        i += 1
    from quote import input_pc
    input_pc.waiting(dest, input_pc.key(h._ip(), h._local()))      # どの PC から入れたか(2026-12-25)
    tmp = dest.with_name(dest.name + ".part")          # 書き終わるまで .part(取り込みが途中のファイルを拾わない)
    tmp.write_bytes(data)
    tmp.replace(dest)
    return {"saved": str(dest.relative_to(INBOX)), "bytes": n}




def _start_new(reason: str, made: list, start: bool = True) -> tuple:
    """取り込んだ図面のうち読み取り待ちがあれば、解析AIを始める。(待ちの数, 始めた結果)"""
    from quote import agent_runner
    todo = [p.stem for p, r in store.load_many(made) if (r.get("extraction") or {}).get("status") == "TODO"]
    agent = None
    if todo and start and agent_runner.config().get("auto_after_ingest"):
        agent = agent_runner.start(f"{reason} {len(todo)}ページ", todo)
    return len(todo), agent


def _buyq_to_quote(items: list, who: str, pc=None) -> dict:
    from quote import buy_draw
    r = buy_draw.to_quote(items, who, LOCK, pc)
    with LOCK:
        todo, agent = _start_new("仕入図", r["made"])
    if r["new"]:
        print(f"仕入先の資料の図面を {len(r['new'])} 枚、自動見積もりに入れました ← {who}")
    return {"n": len(r["new"]), "skip": r["skip"], "same": r["same"], "errors": r["errors"], "todo": todo, "agent": agent}


def ingest_and_start(reason: str, skip=frozenset(), start: bool = True) -> dict:
    """【1】見積もり前 のPDFを【2】へ取り込み、読み取り待ちのページがあれば図面解析(OpenCode)を起動する。"""
    from quote.ingest import SAME, ingest_all
    made = ingest_all(skip=skip)
    same = list(SAME)
    from quote import reentry
    again = list(reentry.AGAIN)
    todo, agent = _start_new(reason, made, start)
    return {"pages": len(made), "todo": todo, "agent": agent, "same": same, "again": again}




_EMPTY = {"n": 0}


def _stop_if_nothing_left() -> None:
    """解析AIが動いているのに【2】に読み取り待ち(TODO)が1つも無い状態が2分半続いたら止める(2026-10-28)。
    最後のページを書き終えた直後は AI が自分で終わるのを待つ(すぐには止めない)"""
    from quote import agent_runner
    if not agent_runner.status(lite=True).get("running"):
        _EMPTY["n"] = 0
        return
    _EMPTY["n"] = 0 if store.todo_pages() else _EMPTY["n"] + 1
    if _EMPTY["n"] >= 5:
        _EMPTY["n"] = 0
        agent_runner.stop("【2】に読み取り待ちが無いため自動")


def _cmd_log(day: str) -> dict:
    """読み取りAIが run.py を実行した時刻の記録(logs/ai_commands/<日付>.log。run.py が書く)。常駐モニターの「スクリプト」タブ用(2026-11-25)"""
    d = ROOT / "logs" / "ai_commands"
    days = sorted((f.stem for f in d.glob("*.log")), reverse=True) if d.exists() else []
    lines = []
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day or ""):
        try:
            lines = [l.split("\t") for l in (d / f"{day}.log").read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()]
        except OSError:
            lines = []
    return {"day": day, "days": days, "lines": lines}


def _auto_ingest_tick() -> None:
    """【1】に直接入れたファイルの取り込み(2026-12-23)。人が解析AIを止めている間は、取り込むだけで始めない"""
    from quote import agent_runner, auto_ingest

    def go(skip):
        with LOCK:
            return ingest_and_start("自動の取り込み", skip, start=not agent_runner.status(lite=True).get("stopped_by_user"))
    r = auto_ingest.tick(go)
    if r and r["pages"]:
        print(f"【1】見積もり前 に入ったファイルを自動で取り込みました: {r['pages']} ページ" + (f" → {r['agent'].get('message')}" if r.get("agent") else ""))


def _sweep_loop() -> None:
    """30秒ごとに【2】を見回り、TODO でなくなったページを【3】へ、【3】から戻されたページを TODO に(2026-10-23)"""
    n = 0
    while True:
        if n == 0:                                       # 起動時: 途中で止まった archive の移動を続け、索引を合わせる(2026-10-30)
            try:
                from quote import archive
                with LOCK:
                    archive.resume()
                    archive.reconcile_index()
            except Exception as ex:  # noqa: BLE001
                print(f"archive の再開・索引合わせができませんでした: {ex}")
        if n % 20 == 0:                                  # 10分ごとに解析済み索引も作り直す(人の訂正・決定を「人確認」に反映)
            try:
                store.write_analyzed_index()
            except Exception as ex:  # noqa: BLE001
                print(f"解析済み索引を作れませんでした: {ex}")

        if n % 2 == 1:                                   # 1分ごとに: 【1】に直接入れたファイルを取り込む(2026-12-23)
            try:
                _auto_ingest_tick()
            except Exception as ex:  # noqa: BLE001
                print(f"【1】見積もり前 の自動の取り込みでエラー(アプリの修正が必要): {type(ex).__name__}: {ex}")
        if n % 4 == 2:                                   # 2分ごとに: TODOが残っていて解析AIが止まっていれば、ボタン無しで続ける(2026-11-04)
            try:
                from quote import agent_runner as _ar
                r0 = _ar.auto_resume()
                if r0 and r0.get("started"):
                    print(f"解析AI 自動で再開: {r0.get('message') or ''}")
            except Exception as ex:  # noqa: BLE001
                print(f"解析AIの自動再開ができませんでした: {ex}")
        if n % 4 == 3:                                   # 2分ごとに: run.py を使えないAIが "_done" を付けた事実ファイルを put --done(2026-11-20)
            try:
                from quote import ai_tools as _at
                _collect_facts()
                if n % 20 == 3:                          # 10分ごとに: page の出力・コード早見表をファイルにしておく(解析待ちの順番は30秒ごとの見回りで書く)
                    from quote import reuse as _ru       # 流用待ち・取りこぼしの流用(2026-11-20)と、流用の指紋の下準備
                    _ru.apply(None, est())
                    _ru.warm(200)
                    _at.prepare_files()
            except Exception as ex:  # noqa: BLE001
                print(f"ファイルだけの解析の受け取りでエラー: {type(ex).__name__}: {ex}")
        if n % 4 == 0:                                   # 2分ごとに: 図面に書いてある回答単価を実績原価へ(db/実績原価_取り込み.jsonl を置いた時だけ。2026-12-24)
            try:
                from quote import actual_inbox
                actual_inbox.apply(LOCK)
            except Exception as ex:  # noqa: BLE001
                print(f"実績原価を取り込めませんでした: {type(ex).__name__}: {ex}")
        if n % 4 == 1:                                   # 2分ごとに、必要な図面だけ再計算と書き方の検査(2026-10-29)
            try:
                mr = {"recalculated": 0, "checked": 0, "changes": []}
                for _ in range(30):                      # 10件ずつ。間で鍵を離すので、画面からの保存が長く待たされない(2026-12-22)
                    with LOCK:
                        m1 = store.maintain(est(), limit=10)
                    for k in mr:
                        mr[k] += m1.get(k) or type(mr[k])()
                    if m1["recalculated"] + m1["checked"] < 10:
                        break
                    time.sleep(0.2)
                if mr["recalculated"] or mr["checked"]:
                    print(f"自動の再計算 {mr['recalculated']} 図面 / 書き方の検査 {mr['checked']} 図面")
                for c in mr.get("changes") or []:            # 値が変わった図面(2026-10-30)
                    print(f"    {c['drawing_no']}: 売価 {c['old'] if c['old'] is not None else '—'} → {c['new'] if c['new'] is not None else '—'}円")
            except Exception as ex:  # noqa: BLE001
                print(f"自動の再計算・検査ができませんでした: {ex}")
        n += 1
        try:
            with LOCK:                                   # 画面からの保存と重ならないように
                r = store.sweep()
            if r["moved"] or r["back"]:
                print(f"見回り: 【3】へ {len(r['moved'])} ページ / 再解析に戻した {len(r['back'])} ページ"
                      + (f"(【3】から【2】へ人が戻した: {', '.join(map(str, r['back'][:5]))})" if r["back"] else ""))
            from quote import access_log
            access_log.sweep_idle()
            try:
                from quote import access_control as _acf
                _acf.flush()                                   # 接続の許可: 最後に見た時刻をまとめて書く
            except Exception:  # noqa: BLE001
                pass
            access_log.prune()                       # 7日より古い操作ログを消す(1日1回)
            _stop_if_nothing_left()
        except Exception as ex:  # noqa: BLE001
            print(f"見回りできませんでした: {ex}")
        time.sleep(30)


def _quiet(sec: int = 300) -> bool:
    """5分以上だれも操作しておらず、裏の作業も動いていない(起動してすぐも除く)"""
    t = max(_RUN.get("last_post") or 0, _RUN.get("last_req") or 0, _RUN.get("boot") or 0)
    return time.time() - t > sec and not _update_busy()


def _review_loop() -> None:
    """見積もりの定期見直しの点検表(calibration/見積もり見直し.md)を月に1回作り直す(2026-12-22 ユーザー指示)"""
    from quote import page_index, review
    page_index._ready.wait()
    time.sleep(600)
    while True:
        try:
            if review.due():
                review.write()
        except Exception as ex:  # noqa: BLE001
            print(f"見積もりの見直し表を作れませんでした(アプリの修正が必要): {type(ex).__name__}: {ex}")
        time.sleep(6 * 3600)


def _image_cache_loop() -> None:
    """画像の控え(SSD)の片付けと、新しい図面の画像を先に控えておく(NAS の時だけ。2026-12-22)"""
    from quote import local_cache as lc, page_index
    lc.start()
    if not lc.on():
        return
    page_index._ready.wait()
    n = 0
    while True:
        try:
            if n % 12 == 0:
                lc.tidy()
            idle = lambda: time.time() - (_RUN.get("last_req") or 0) > 10      # noqa: E731  だれかが使っている間はしない
            if idle():
                rows = store.newest_first(page_index.rows())[:300]
                lc.warm([(DONE if r["scope"] == "done" else WORK) / r["folder"] / f"{r['id']}.json" for r in rows], idle)
        except Exception as ex:  # noqa: BLE001
            print(f"画像の控えの準備で失敗(アプリの修正が必要): {type(ex).__name__}: {ex}")
        n += 1
        time.sleep(300)


def _auto_ingest_on_start() -> None:
    """起動時の自動取り込み(ユーザー指示 2026-10-22)。【1】にPDFがあれば取り込む。失敗してもアプリは止めない。"""
    try:
        from quote.paths import INBOX
        from quote.ingest import remove_empty_dirs
        gone = remove_empty_dirs(INBOX)                  # PDFが無くても、空の案件フォルダは消す
        if gone:
            print(f"【1】見積もり前 の空のフォルダを消しました: {', '.join(gone)}")
        if INBOX.exists() and any(p.suffix.lower() == ".pdf" for p in INBOX.rglob("*")):   # サブフォルダの中も見る
            with LOCK:
                r = ingest_and_start("起動時の自動取り込み")
            print(f"起動時の自動取り込み: {r['pages']} ページ" + (f" → {r['agent'].get('message')}" if r.get("agent") else ""))
    except Exception as ex:  # noqa: BLE001
        print(f"起動時の自動取り込みができませんでした: {ex}")


def _who_is_on(port: int) -> Optional[dict]:
    """そのポートで動いている見積アプリの情報(どのフォルダのアプリか)。古い版・別のアプリなら {}、空いていれば None。"""
    import socket
    import urllib.request
    with socket.socket() as s:
        s.settimeout(0.5)
        if s.connect_ex(("127.0.0.1", port)) != 0:
            return None
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=2) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:  # noqa: BLE001  古い版(ping が無い)・別のアプリ
        return {}


def _quick(rows: list, lim: int, per_group=None) -> list:
    """初めの表示用の数件。per_group なら 解析待ち・解析不可・解析済 それぞれ新しい順に lim 件(どのボタンでもすぐ何か出るように)"""
    if not per_group:
        return rows[:lim]
    out, cnt = [], {}
    for r in rows:
        g = "TODO" if r.get("extraction") == "TODO" else ("SKIP" if r.get("status") == "SKIP" else "DONE")
        if cnt.get(g, 0) < lim:
            cnt[g] = cnt.get(g, 0) + 1
            out.append(r)
    return out


def _rows_cached(scope: str) -> list:
    """一覧の行。見積アプリの控え(src/quote/page_index.py)から。変わったページだけ作り直してある(2026-12-22)"""
    from quote import page_index
    page_index.start()
    return page_index.rows(scope)


class _Server(ThreadingHTTPServer):
    """ポートを横取りされないサーバー(2026-11-11)。
    Python の HTTPServer は既定で SO_REUSEADDR を付けるので、Windows では別のアプリが同じポートで「二重に」起動でき、
    見積アプリの画面に別のアプリが出たり、その逆が起きる。見積アプリは独占(SO_EXCLUSIVEADDRUSE)でポートを取る。"""
    allow_reuse_address = sys.platform != "win32"   # Linux の SO_REUSEADDR は二重起動を許さないので付ける(再起動直後も待たない)

    def server_bind(self):
        import socket as _s
        if sys.platform == "win32" and hasattr(_s, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(_s.SOL_SOCKET, _s.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


_RUN: dict = {}


def _corr_ensure() -> None:
    """起動した時の補正値を履歴に残しておく(まだ無い時・ファイルを直接直した時だけ増える。2026-12-25)"""
    try:
        from quote import corr_book
        est()                                      # 補正値のファイルが無ければ、ここで作られる
        corr_book.ensure()
        from quote import input_pc
        n = input_pc.fill_from_log({str(r["id"]).rsplit("_p", 1)[0]: r.get("input_at") for r in _rows_cached("all")}, lambda ip: ip in ("127.0.0.1", "::1") or ip in (_RUN.get("self_ips") or ()))
        if n:
            print(f"入力PC の記録を、残っている操作の記録から {n} 件埋めました")
    except Exception as ex:  # noqa: BLE001
        print(f"補正値の履歴・入力PC の記録を残せませんでした: {type(ex).__name__}: {ex}")


def main(open_browser: bool = True) -> None:
    """起動。フォルダを移した後に古いアプリが残っていても、別のポートで今のフォルダのアプリを開く。
    NAS(\\サーバー\共有\…)に置いても動く(場所はすべてこのファイルの位置から決める)。"""
    for d in (WORK, DONE, OUT):
        d.mkdir(parents=True, exist_ok=True)
    from quote import access_log, tray
    quiet = tray.quiet_start()                 # 更新の後の起動し直し: 画面を開かない(2026-12-24 ユーザー指示)
    tray_mode = "--tray" in sys.argv           # 見積アプリ常駐.bat から(タスクトレイに常駐。2026-11-16)
    tray.tee_output()                       # ターミナルの文字を logs/console/日付.log と常駐モニターにも(2026-11-16)
    access_log.stamp_print()                # 画面の文字に時刻を付ける(2026-10-28)
    if tray_mode:
        tray.console_setup()
        from quote import guard
        guard.begin()
    from quote import server_info
    scfg = server_info.config()
    lan = bool(scfg.get("share_on_lan"))
    port = int(scfg.get("port") or PORT)
    # ポートの割り当て(2026-11-11): 見積アプリは 8765〜8769 だけを使う(ほかのアプリ用のポートに入らない)。
    #   割り当て表 = 【6】DATA/docs/ポート割り当て.md(Z0140 アセンブリビューワー等とぶつけない)
    first = port
    for _ in range(5):
        who = _who_is_on(port)
        if who is None:
            break
        if who.get("data") == str(ROOT):          # 同じフォルダのアプリがもう動いている → それを開くだけ
            url = f"http://localhost:{port}"
            print(f"見積アプリはもう起動しています: {url}")
            if tray_mode:
                tray.message(f"見積アプリはもう起動しています({url})。\nターミナル(見積アプリ起動.bat)で動いている時は、その窓を閉じてから「見積アプリ常駐」を起動してください。")
            if (open_browser or tray_mode) and not quiet:
                webbrowser.open(url)
            return
        what = "別の場所の見積アプリ" if who.get("data") else "見積アプリ以外のアプリ"
        print(f"ポート {port} は{what}が使っています → {port + 1} を試します(ほかのアプリはポート割り当て表のポートに変えてください)")
        port += 1
    else:
        print(f"ポート {first}〜{port - 1} がすべて使われていて起動できません。ほかのアプリを止めてから起動し直してください")
        if tray_mode:
            tray.message(f"ポート {first}〜{port - 1} がすべて使われていて、見積アプリを起動できません。")
        raise SystemExit(1)
    srv = None
    for t in range(20):                            # 再起動直後(前の接続の後片付け中)は少し待って取り直す(最大1分)
        try:
            srv = _Server(("0.0.0.0" if lan else "127.0.0.1", port), H)
            break
        except OSError as ex:
            print(f"ポート {port} をまだ使えません({ex.strerror or ex})。{3}秒後にもう一度試します")
            time.sleep(3)
    if srv is None:
        print(f"ポート {port} を取れませんでした。ほかのアプリがこのポートを使っていないか確認して、起動し直してください")
        if tray_mode:
            tray.message(f"ポート {port} を取れず、見積アプリを起動できませんでした。")
        raise SystemExit(1)
    # 見積アプリのアドレスは1つにそろえる(2026-12-19 ユーザー指示): サーバーPCでもほかの PC でも同じ http://<LANのアドレス>:<ポート>。
    # サーバーPCで localhost のまま使うと、そのアドレスをまねたショートカットがほかの PC で開けないため
    _ips = server_info.lan_ips() if lan else []
    # 既定は PC 名(IP アドレスが変わっても同じアドレスで開ける。2026-12-19 ユーザー指示)。config/server.yaml の public_host で変えられる(IP にする時など)
    import socket as _so
    _host = str(scfg.get("public_host") or "").strip() or (_so.gethostname().lower() if lan else "localhost")
    url = f"http://{_host}:{port}"
    _RUN.update({"url": url, "host": _host, "port": port, "self_ips": set(_ips), "lan": lan, "boot": time.time()})
    print(f"見積アプリ起動: {url}  " + ("(タスクトレイに常駐。終了はトレイの「見」アイコンを右クリック →「終了」)" if tray_mode else "(終了は Ctrl+C か この窓を閉じる)"))
    server_info.start(port, lan)
    from quote import page_index as _pi
    threading.Thread(target=_corr_ensure, daemon=True).start()
    threading.Thread(target=_image_cache_loop, daemon=True).start()
    threading.Thread(target=_review_loop, daemon=True).start()
    _pi.start()                                      # 図面の控え(一覧をすぐ出す。NAS は変わった所だけ見る。2026-12-22)
    if lan:                                          # LAN のほかの PC の「見積サーバーはどこ?」に答える(2026-12-20)
        from quote import netcheck as _nc
        from quote.server_id import sid as _sid
        _nc.start_responder({"host": _host, "sid": _sid(), "url": url, "base": str(BASE), "pid": os.getpid()})
    try:
        from quote import access_control as _acm
        _n = _acm.migrate_from_history(_ips)            # 接続の許可を初めて使う時: これまでの接続PCを全部 許可にしておく(2026-12-21)
        if _n:
            print(f"接続の許可: これまでつないでいた PC {_n}台を許可にしました(常駐モニター →「接続PCと許可」で外せます)")
    except Exception as ex:  # noqa: BLE001
        print(f"接続の許可の準備ができませんでした(db フォルダを確認): {ex}")
    try:
        from quote import quote_sheet as _qs0
        threading.Timer(20, _qs0.resume_ai_requests).start()   # 頼んだままの見積書フォーマットの解析を自動で(2026-12-21)
        from quote import perf as _pf0
        threading.Thread(target=_pf0.daily_loop, args=(_quiet,), daemon=True).start()   # NAS とこの PC のディスクの速さ: 1日1回、だれも使っていない時だけ(2026-12-23 ユーザー指示)
        from quote import tidy as _td0
        threading.Thread(target=_td0.daily_loop, args=(_quiet,), daemon=True).start()   # 解析AIの使い終わった作業用ファイルと、【2】の抜け殻フォルダを消す(2026-12-23 ユーザー指示)
    except Exception as ex:  # noqa: BLE001
        print(f"見積書フォーマットの解析を頼み直せませんでした: {ex}")
    from quote import tray as _tray_af
    _tray_af.refresh_autostart()                     # フォルダごと動かした後も、サインイン時に今の場所から起動するように(2026-12-19)
    threading.Thread(target=_auto_ingest_on_start, daemon=True).start()
    threading.Thread(target=_sweep_loop, daemon=True).start()
    try:
        from quote import agent_runner as _ar0
        _ar0.resume_choice()                                             # 人が選んだAI(Claude など)で読んでいる途中だったら、残りも同じAIで(2026-12-24)
        _ar0.adopt()                                                     # 再起動の前から動いている解析AIを見守る(2026-11-20)
    except Exception as ex:  # noqa: BLE001
        print(f"再起動前の解析AIの確認でエラー: {ex}")
    from quote import agent_runner as _ar0
    from quote import ai_window as _aw0
    threading.Thread(target=_aw0.loop, daemon=True).start()              # 時間を決めて解析(2026-12-24)
    threading.Thread(target=_ar0.usage_start, daemon=True).start()       # 使ったトークンの記録(2026-12-24)
    threading.Thread(target=_ar0.check_token_on_start, daemon=True).start()
    from quote import model_watch as _mw                 # OpenCode の無料モデルの一覧を1日1回確かめる(2026-11-19)
    threading.Thread(target=_mw.loop, daemon=True).start()
    threading.Thread(target=_ar0.console_loop, daemon=True).start()   # ターミナルの入力を受ける(OpenCode が止まった時に「Claudeに処理させますか?」の答え。2026-11-11)    # 起動時に解析AIのトークンがあるかを1回だけ確かめてターミナルに出す(2026-11-04)
    from quote import hakudo_auto                        # 白銅の Web 見積を裏で1件ずつ自動で取る(2026-10-30 B案)
    threading.Thread(target=hakudo_auto.loop, args=(est, LOCK, _hakudo_mod), daemon=True).start()
    from quote import buy5_batch as _b5                   # 【5】の資料をまとめて読む(「解析する」を押した時・夜間の自動再開。2026-12-23)
    threading.Thread(target=_b5.loop, args=(_buyq_recalc, lambda: _BUYQ_Q.unfinished_tasks > 0, lambda: _quiet(600)), daemon=True).start()
    from quote import buy_draw as _bd                     # 仕入先の資料から図面のページを見分ける(2026-12-24)
    threading.Thread(target=_bd.loop, daemon=True).start()
    threading.Thread(target=_buyq_requeue, daemon=True).start()
    from quote import buy_quotes as _bq0
    _bq0.master_init()                                    # 取引先一覧(マスター)がまだ無ければ、今までの仕入先の表から作る(2026-12-24)
    from quote import buy_watch as _bw                    # 決めたフォルダを30分ごとに見て、【5】へコピーする(2026-12-24)
    threading.Thread(target=_bw.loop, daemon=True).start()
    from quote import purchase as _purchase
    threading.Thread(target=_purchase.loop, args=(est, LOCK), daemon=True).start()
    from quote import preread as _preread
    threading.Thread(target=_preread.loop, args=(LOCK,), daemon=True).start()
    from quote import shinx_auto                          # シンクスの見積を裏で1件ずつ(白銅とは別。2026-12-22)
    threading.Thread(target=shinx_auto.loop, args=(est, LOCK), daemon=True).start()
    from quote import quote_no                            # Web見積の番号(履歴の画面。2026-12-24)
    threading.Thread(target=quote_no.loop, args=(LOCK,), daemon=True).start()
    from quote import dimcheck as _dimcheck                 # 外形寸法の照合(PDFの文字 → 無ければ OCR。2026-12-22)
    threading.Thread(target=_dimcheck.loop, args=(LOCK,), daemon=True).start()
    from quote import agent_runner as _ar0
    _ar0.COLLECT = _collect_facts
    from quote import updater as _updater
    threading.Thread(target=_updater.loop, args=(_update_busy,), daemon=True).start()          # GitHub の新しい版を30分ごとに確かめる(2026-12-19)     # 下読み: AI の前にアプリが OCR で図番・材質を読む(2026-12-18)     # 購入品(ミスミ)の価格を裏で取る(2026-11-02)
    if lan:
        ips = server_info.lan_ips()
        print(f"  アドレス(サーバーPCもほかの PC も同じ): {url}")
    print(f"  プログラムとデータ: {ROOT}")
    print(f"  見積もりのフォルダ: {BASE}")
    if tray_mode:
        def _quit():
            import atexit
            try:
                atexit._run_exitfuncs()            # server.json を stopped に
            finally:
                if tray.STATE.get("restart"):      # 再起動: 解析AI(OpenCode)は止めない。起動し直したアプリが見守る(2026-11-20 ユーザー指示)
                    os._exit(0)
                tray.kill_self_tree()              # 終了: 解析AI(OpenCode 等)も一緒に止める(ターミナルを閉じた時と同じ)
        if tray.start_tray(url, _quit):
            print("タスクトレイに常駐しました(ターミナルは隠します。様子は常駐モニターで見られます)")
            tray.show_console(False)
        try:
            guard.start(port)                  # 落ちたら自動で起動し直す見張り役(2026-12-24 ユーザー指示)
        except Exception as ex:  # noqa: BLE001
            print(f"[!] 見張り役を出せませんでした。落ちても自動では起動し直しません(アプリの修正が必要): {ex}")
        if not quiet:
            threading.Timer(1.0, lambda: webbrowser.open(url)).start()     # 常駐で起動した瞬間に見積アプリの画面を開く(2026-12-20 ユーザー指示)
    elif open_browser and not quiet:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        if tray_mode:
            guard.expect("quit")


if __name__ == "__main__":
    main(open_browser="--no-browser" not in sys.argv and "--tray" not in sys.argv)
