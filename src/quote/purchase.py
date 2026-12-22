r"""購入品(ミスミ等)の価格を、型番からアプリが取る(2026-11-02 ユーザー指示)。

- 読み取りAIが「購入品メーカー」「購入品型番」(rec.purchased.maker / model)を書いた図面が対象。
- メーカーが MISUMI / ミスミ なら、ミスミの「価格を確認」と同じ問い合わせ(api-jp.misumi-ec.com の価格計算)で、数量1の単価を取る。
- ミスミで取れなければモノタロウを型番で検索し、型番が一致する商品の単価(税抜)を取る。両方ダメならそこで終わり(取れずを記録。型番が変わればまた対象)。
- 取れた金額は rec.material_quote_web[misumi|monotaro] に白銅の Web 見積と同じ形で入れる → 材料費(材料候補)に入り、一覧に「ミ」「モ」アイコン。
- 白銅の自動見積は購入品の図面を対象にしない(material_quote.choice)。
"""
from __future__ import annotations

import html
import json
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Optional

MISUMI_API = "https://api-jp.misumi-ec.com/price-delivery-calculation/v1/sales-price-delivery/check"
MISUMI_PAGE = "https://jp.misumi-ec.com/"
MONOTARO_SEARCH = "https://www.monotaro.com/s/?q="
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
SUPS = ("misumi", "monotaro")
LABEL = {"misumi": "ミスミ", "monotaro": "モノタロウ"}
_STATE = {"last": None, "last_at": None}


def _n(s) -> str:
    return unicodedata.normalize("NFKC", str(s or "")).strip()


def info(rec: dict) -> dict:
    """{maker, model, misumi(bool), model_ai, by}"""
    p = rec.get("purchased") or {}
    maker, model = _n(p.get("maker")), _n(p.get("model")).upper().replace(" ", "")
    return {"maker": maker, "model": model, "misumi": bool(re.search(r"MISUMI|ミスミ", maker.upper())),
            "model_ai": _n(p.get("model_ai")) or None, "by": p.get("model_by")}


def set_model(rec: dict, model: str) -> None:
    """人が型番を直す(2026-12-11 ユーザー指示: 解析AIが読んだ型番を、人が直して取り直せるように)。AIの型番は model_ai に残す"""
    p = rec.setdefault("purchased", {})
    if not p.get("model_ai"):
        p["model_ai"] = p.get("model")
    p["model"] = _n(model)
    p["model_by"] = "人"
    p["model_at"] = datetime.now().isoformat(timespec="seconds")
    rec.pop("purchase_fail", None)


def is_purchased(rec: dict) -> bool:
    i = info(rec)
    return bool(i["maker"] and i["model"])


def _key(model: str, qty: int = 1) -> str:
    return f"{model}|{qty}"


# ミスミで売っている他社品のブランドコード(ミスミのカタログ番号 "SUS1_0002_2022" などの頭。2026-12-11)。
# 表に無いメーカーは「メーカー名の英字 + 1」で試す(例 SUS → SUS1)
MISUMI_BRANDS = {"ミスミ": "MSM1", "MISUMI": "MSM1", "SUS": "SUS1", "エスユーエス": "SUS1"}


def _brand_codes(maker: str) -> list:
    m = _n(maker).upper()
    out = []
    for k, v in MISUMI_BRANDS.items():
        if k.upper() in m:
            out.append(v)
    ascii_ = re.sub(r"[^A-Z0-9]", "", m)
    if ascii_ and 2 <= len(ascii_) <= 6:
        out.append(ascii_ + "1")
    return list(dict.fromkeys(out + ["MSM1", None]))


def misumi(model: str, qty: int = 1, maker: str = "") -> dict:
    """ミスミの価格(税抜単価)。商品ページの「価格を確認」と同じ問い合わせ。ログイン不要"""
    base = {"source": "misumi", "code": model, "qty": qty, "unit_name": "個", "at": datetime.now().isoformat(timespec="seconds")}
    r = None
    for brand in _brand_codes(maker):             # メーカーのブランド(SUS → SUS1 など)→ ミスミブランド → 指定なし(2026-12-11)
        r = _misumi_one(model, qty, brand, base)
        if r.get("ok") or "接続できません" in str(r.get("error")):
            return r
    return r


def _misumi_one(model: str, qty: int, brand: Optional[str], base: dict) -> dict:
    d = {"inputProductCode": model, "qty": qty}
    if brand:
        d["brandCode"] = brand
    body = json.dumps({"detailList": [d], "useSlideFlag": "1"}).encode("utf-8")
    req = urllib.request.Request(MISUMI_API, data=body, method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json, text/plain, */*", "X-Client-Program": "JP_EC", "X-Language-Code": "JPN",
        "Origin": "https://jp.misumi-ec.com", "Referer": MISUMI_PAGE, "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            j = json.loads(r.read().decode("utf-8"))
    except Exception as ex:  # noqa: BLE001
        return {**base, "ok": False, "error": f"ミスミに接続できませんでした: {type(ex).__name__}: {ex}"}
    errs = [str(e.get("errorMessage") or e) for e in j.get("errorMessageList") or []]
    d = (j.get("detailList") or [{}])[0] or {}
    sp = d.get("salesPrice") or {}
    try:
        unit = float(sp.get("salesUnitPrice"))
    except (TypeError, ValueError):
        return {**base, "ok": False, "error": "ミスミで型番が見つからない" + (f"({'; '.join(errs)[:60]})" if errs else "")}
    lt = d.get("leadTime") or {}
    prod = d.get("product") or {}
    return {**base, "ok": True, "unit_price": round(unit), "total": round(unit) * qty, "name": prod.get("productName"),
            "maker": prod.get("brandName") or "ミスミ", "delivery": f"{lt.get('actualShippingDays')}日目出荷" if lt.get("actualShippingDays") else "",
            "url": f"https://jp.misumi-ec.com/vona2/result/?Keyword={urllib.parse.quote(model)}"}


def _text(body: str) -> str:
    t = re.sub(r"(?is)<(script|style|noscript).*?</\1>", " ", body)
    t = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|h\d|a|span)>", "\n", t)
    t = html.unescape(re.sub(r"(?s)<[^>]+>", " ", t))
    return "\n".join(x.strip() for x in t.splitlines() if x.strip())


def monotaro(model: str, maker: str = "") -> dict:
    """モノタロウを型番で検索し、商品名の最後が型番と一致する物の単価(税抜)。メーカーが分かれば合う物を優先"""
    base = {"source": "monotaro", "code": model, "qty": 1, "unit_name": "個", "at": datetime.now().isoformat(timespec="seconds")}
    url, body = "", ""
    # 「SFF-244/L=740/KTW」のような長さ指定付きの型番は、そのままだと検索ページが 404 になる → 長さ指定の前までで検索し直す(2026-12-11)
    for q in dict.fromkeys([model, re.split(r"[/=]|L=|-L\d", model)[0].rstrip("-/ ")]):
        if not q:
            continue
        url = MONOTARO_SEARCH + urllib.parse.quote(q)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "ja"}), timeout=30) as r:
                body = r.read().decode("utf-8", "replace")
            break
        except urllib.error.HTTPError as ex:
            if ex.code == 404:
                continue
            return {**base, "ok": False, "error": f"モノタロウに接続できませんでした: HTTP {ex.code}"}
        except Exception as ex:  # noqa: BLE001
            return {**base, "ok": False, "error": f"モノタロウに接続できませんでした: {type(ex).__name__}: {ex}"}
    if not body:
        return {**base, "ok": False, "error": "モノタロウで型番が見つからない"}
    want = re.sub(r"[\s\-]", "", model.upper())
    hits = []
    for m in re.finditer(r'(?s)<h2[^>]*>\s*<a[^>]*>(.*?)</a>\s*</h2>(.{0,600}?)BrandText[^>]*>(.*?)<(.{0,900}?)EnMark[^>]*>[^<]*</span>\s*([\d,]+)', body):
        name = _n(html.unescape(re.sub(r"<[^>]+>", "", m.group(1))))
        toks = [re.sub(r"[\s\-]", "", t) for t in re.split(r"[\s\[\]【】()（）]+", name.upper()) if t]
        if want in toks:                              # 商品名の中に型番がそのまま入っている物だけ(SS6001ZZ-T などは別物)
            hits.append({"name": name, "maker": _n(html.unescape(m.group(3))), "unit_price": int(m.group(5).replace(",", ""))})
    if maker:
        mk_hits = [h for h in hits if _n(maker).upper()[:4] in _n(h["maker"]).upper()]
        hits = mk_hits or hits
    if not hits:
        return {**base, "ok": False, "error": "モノタロウで型番が見つからない"}
    h = hits[0]
    return {**base, "ok": True, "unit_price": h["unit_price"], "total": h["unit_price"], "name": h["name"], "maker": h["maker"], "url": url}


def research(rec: dict) -> dict:
    """ミスミ → だめならモノタロウ。戻り値 {ok, supplier, result, errors}。
    2026-12-11: メーカーがミスミでなくても、まずミスミで調べる(SUS のアルミフレームなどミスミで買える物が多い)"""
    i = info(rec)
    errors = []
    r = misumi(i["model"], 1, i["maker"])
    if r.get("ok"):
        return {"ok": True, "supplier": "misumi", "result": r, "errors": errors}
    errors.append(r.get("error"))
    r = monotaro(i["model"], "" if i["misumi"] else i["maker"])
    if r.get("ok"):
        return {"ok": True, "supplier": "monotaro", "result": r, "errors": errors}
    errors.append(r.get("error"))
    return {"ok": False, "supplier": None, "result": None, "errors": errors}


def store_result(rec: dict, res: dict) -> None:
    """結果を rec に入れる(取れた物は material_quote_web、両方ダメなら purchase_fail)"""
    i = info(rec)
    k = _key(i["model"])
    if res.get("ok"):
        web = rec.setdefault("material_quote_web", {}).setdefault(res["supplier"], {})
        web.setdefault("items", {})[k] = res["result"]
        web["confirmed"] = k
        rec.pop("purchase_fail", None)
    else:
        rec["purchase_fail"] = {"key": k, "errors": res.get("errors"), "at": datetime.now().isoformat(timespec="seconds")}


def state(rec: dict) -> str:
    """todo / done / fail / skip"""
    if not is_purchased(rec) or (rec.get("extraction") or {}).get("status") in (None, "TODO", "SKIP"):
        return "skip"
    k = _key(info(rec)["model"])
    for s in SUPS:
        w = (rec.get("material_quote_web") or {}).get(s) or {}
        if ((w.get("items") or {}).get(k) or {}).get("ok"):
            return "done"
    if (rec.get("purchase_fail") or {}).get("key") == k:
        return "fail"
    return "todo"                                      # 購入品は全部調べる(ミスミ → モノタロウ。2026-12-11)


def view(rec: dict) -> Optional[dict]:
    """図面詳細の「材料候補」に出す購入品の欄(購入品の図面だけ)"""
    if not is_purchased(rec):
        return None
    i = info(rec)
    k = _key(i["model"])
    got = None
    for s in SUPS:
        it = (((rec.get("material_quote_web") or {}).get(s) or {}).get("items") or {}).get(k)
        if it and it.get("ok"):
            got = {**it, "supplier": s, "label": LABEL[s]}
    return {"maker": i["maker"], "model": i["model"], "misumi": i["misumi"], "got": got, "fail": rec.get("purchase_fail") if state(rec) == "fail" else None,
            "model_ai": i["model_ai"], "by": i["by"]}


def loop(est_fn, lock) -> None:
    """アプリの裏で回す: 購入品(ミスミ)の価格を1件ずつ取る。対象が無い時は5分休む"""
    from . import store
    time.sleep(90)
    _ensure_index()                                    # 似た型番の索引を裏で作り始める(2026-12-14)
    while True:
        try:
            nxt = next(((p, rec) for p, rec in store.load_many(store.iter_json("all"), cached=True) if state(rec) == "todo"), None)
            if not nxt:
                time.sleep(300)
                continue
            p, rec = nxt
            res = research(rec)
            with lock:
                rec = store.load(p)
                store_result(rec, res)
                rec = est_fn().apply(rec)
                store.save(p, rec)
            index_put(rec, p.stem)
            dn = (rec.get("header") or {}).get("drawing_no") or p.stem
            now = datetime.now().strftime("%H:%M")
            msg = (f"{LABEL[res['supplier']]} {res['result']['unit_price']}円" if res.get("ok") else "取れず(" + " / ".join(e for e in res.get("errors") or [] if e)[:80] + ")")
            print(f"購入品の価格 {dn} {info(rec)['model']} … {msg}")
            _STATE.update(last=f"{dn}: {msg}", last_at=now)
            time.sleep(15)
        except Exception as ex:  # noqa: BLE001
            print(f"購入品の価格の取得で失敗: {type(ex).__name__}: {ex}")
            time.sleep(120)


# ---------------------------------------------------------------- 似た型番(過去の購入品・仕入れ見積)と価格(2026-12-14 ユーザー指示)
# 図面詳細の購入品の欄に、型番の頭でも途中でも似ている過去の物と価格を出す → 人が型番を類推して入れる。
# 索引: 全図面の購入品(型番・メーカー・取れた価格)+ 仕入れ見積の行(品名・図番に型番らしい英数字がある物)。
# 全図面を読むのは NAS で時間がかかるので、裏で作って db/purchase_index.json に置き、10分ごとに作り直す。価格を取った図面はその場で書き足す。
import threading as _th
from pathlib import Path as _Path

_IDX: dict = {"items": {}, "at": 0.0, "building": False}
_IDX_LOCK = _th.Lock()


def _idx_path() -> _Path:
    from .paths import DB
    return DB / "purchase_index.json"


def _clean(s) -> str:
    """比べる用: 全角半角・大文字・空白をそろえ、記号(- / = . _)も外す"""
    return re.sub(r"[\s\-‐‑‒–—―−ｰー/=._,()（）]", "", _n(s).upper())


def _entry(rec: dict, pid: str) -> Optional[dict]:
    if not is_purchased(rec):
        return None
    i = info(rec)
    if not i["model"]:
        return None
    k = _key(i["model"])
    got = None
    for s in SUPS:
        it = (((rec.get("material_quote_web") or {}).get(s) or {}).get("items") or {}).get(k)
        if it and it.get("ok"):
            got = {"price": it.get("unit_price"), "source": LABEL[s], "url": it.get("url"), "at": it.get("at"), "name": it.get("name")}
    h = rec.get("header") or {}
    return {"model": i["model"], "maker": i["maker"], "id": pid, "drawing_no": h.get("drawing_no"), "title": h.get("title") or h.get("name"),
            "price": (got or {}).get("price"), "source": (got or {}).get("source") or ("取れず" if rec.get("purchase_fail") else "未取得"),
            "url": (got or {}).get("url"), "at": (got or {}).get("at"), "by": i["by"]}


def index_put(rec: dict, pid: str) -> None:
    """1図面ぶんを索引に書き足す(価格を取った直後など)"""
    e = _entry(rec, pid)
    with _IDX_LOCK:
        if e:
            _IDX["items"][pid] = e
        else:
            _IDX["items"].pop(pid, None)


def _build_index() -> None:
    from . import store
    try:
        items = {}
        for p, rec in store.load_many(store.iter_json("all"), cached=True):
            e = _entry(rec, p.stem)
            if e:
                items[p.stem] = e
        now = time.time()
        with _IDX_LOCK:
            _IDX.update(items=items, at=now)
        try:
            _idx_path().write_text(json.dumps({"at": now, "items": items}, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
    except Exception:  # noqa: BLE001  索引は無くても困らない(次の回に作る)
        pass
    finally:
        _IDX["building"] = False


def _ensure_index() -> None:
    if not _IDX["at"]:
        try:
            d = json.loads(_idx_path().read_text(encoding="utf-8"))
            with _IDX_LOCK:
                if not _IDX["at"]:
                    _IDX.update(items=d.get("items") or {}, at=float(d.get("at") or 1))
        except (OSError, ValueError):
            pass
    if time.time() - _IDX["at"] > 600 and not _IDX["building"]:
        _IDX["building"] = True
        _th.Thread(target=_build_index, daemon=True).start()


def _lcs(a: str, b: str) -> tuple[int, int]:
    """一番長い共通部分の (長さ, b の中の始まり)"""
    best, pos = 0, 0
    prev = [0] * (len(b) + 1)
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        ai = a[i - 1]
        for j in range(1, len(b) + 1):
            if ai == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best:
                    best, pos = cur[j], j - cur[j]
        prev = cur
    return best, pos


def _score(q: str, m: str) -> tuple[float, str, int, int]:
    """(点数, 似方, 一致の長さ, 一致の始まり)。q・m は _clean 済み"""
    if not q or not m:
        return 0, "", 0, 0
    if q == m:
        return 100, "同じ", len(m), 0
    pre = 0
    for x, y in zip(q, m):
        if x != y:
            break
        pre += 1
    ln, pos = _lcs(q, m)
    if pre >= 3 and pre * 1.5 >= ln:
        return pre * 1.5 + ln / max(len(q), len(m)), "頭が同じ", pre, 0
    if ln >= 4:
        return ln + ln / max(len(q), len(m)), "途中が同じ", ln, pos
    return 0, "", 0, 0


_TOKEN = re.compile(r"[A-Z0-9][A-Z0-9\-/=.]{3,}")


def _quote_entries() -> list[dict]:
    """仕入れ見積の行のうち、品名・図番に型番らしい英数字(英字と数字の両方を含む5文字以上)がある物"""
    out = []
    try:
        from . import buy_quotes as bq
        for q in bq.all_quotes():
            if q.get("ignored") or not q.get("unit_price"):
                continue
            for t in set(_TOKEN.findall(_n(f"{q.get('name') or ''} {q.get('drawing_no') or ''}").upper())):
                if len(_clean(t)) >= 5 and re.search(r"[A-Z]", t) and re.search(r"\d", t):
                    out.append({"model": t, "maker": q.get("supplier"), "id": None, "drawing_no": q.get("drawing_no"), "title": q.get("name"),
                                "price": q.get("unit_price"), "source": f"仕入れ見積 {q.get('supplier') or ''}".strip(), "url": bq.doc_url(q),
                                "at": q.get("date"), "qty": q.get("qty")})
    except Exception:  # noqa: BLE001
        pass
    return out


def similar(model: str, exclude_id: str = "", limit: int = 12) -> dict:
    """似た型番の過去の物。{items: [...], building: bool}。価格がある物を先に"""
    _ensure_index()
    q = _clean(model)
    if len(q) < 3:
        return {"items": [], "building": _IDX["building"] and not _IDX["items"]}
    with _IDX_LOCK:
        pool = [e for e in _IDX["items"].values() if e.get("id") != exclude_id]
    pool += _quote_entries()
    hits, seen = [], set()
    for e in pool:
        sc, how, ln, pos = _score(q, _clean(e["model"]))
        if sc <= 0:
            continue
        k = (_clean(e["model"]), e.get("source"), e.get("price"))
        if k in seen:
            continue
        seen.add(k)
        hits.append({**e, "score": round(sc, 2), "how": how, "match": _match_text(e["model"], ln, pos)})
    hits.sort(key=lambda h: (-h["score"], h.get("price") is None, -(len(str(h.get("at") or "")))))
    return {"items": hits[:limit], "building": _IDX["building"] and not _IDX["items"], "count": len(hits)}


def _match_text(model: str, ln: int, pos: int) -> str:
    """一致した部分(記号を外した文字で ln 文字、pos から)を、元の型番の文字で返す(画面で太字にする)"""
    if not ln:
        return ""
    keep = [i for i, c in enumerate(_n(model).upper()) if _clean(c)]
    if pos + ln > len(keep):
        return ""
    s = _n(model).upper()
    return s[keep[pos]: keep[pos + ln - 1] + 1]
