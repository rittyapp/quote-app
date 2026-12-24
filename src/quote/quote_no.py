"""材料屋のWeb見積の番号(白銅の Web見積番号・シンクスの お見積No.)。

- 番号は見積の履歴の画面にある(2026-12-24 ユーザー指示: 一覧に番号も出す)。履歴は「見るだけ」。見積・再見積・注文・見積書の発行はしない
- シンクス: 履歴の行と図面の見積を、日付・材質・寸法・員数・単価・注番で結び付ける。白銅: 見積した後の画面に番号が入っている(hakudo_web.web_no)
- peek(): 履歴の画面の写しを .cache/quote_no に1回だけ置く(画面の作りを調べる・変わった時に直すため。社外には出さない)
"""
from __future__ import annotations

import html
import json
import re
import time
import unicodedata
import urllib.parse
from datetime import datetime, timedelta

from . import hakudo_web as hw, shinx_web as sx
from .material_quote import config as mcfg

OUT = sx.CACHE / "quote_no"
KEEP_DAYS = 55                               # シンクスの履歴で日付を選べるのは約2か月前まで
PEEK_V = 3                                   # 写しの取り方を変えたら上げる(もう一度だけ取る)


def shinx_history(op, d_from: str, d_to: str, **over) -> str:
    """シンクスのお見積履歴を日付で検索した画面(検索ボタンと同じ通信。日付は 2026/12/24 の形)"""
    url, body = sx._req(op, f"{sx._base()}/W004000_mitsumoririreki")
    if not sx._logged_in(url, body):
        raise sx.SessionLost
    f = hw._form(body, "SearchForm")
    names = {k for k, _ in f.fields}
    if not {"MitsumoriDate_From", "MitsumoriDate_To", "Order_Row"} <= names:
        raise sx.PageError("お見積履歴の検索欄が見つかりません")
    put = {"MitsumoriDate_From": d_from, "MitsumoriDate_To": d_to, "MitsumoriDate_Range": "から", "Order_Row": "100", **over}
    data = [(k, put.get(k, v)) for k, v in f.fields] + [("submitButton", "Search")]
    url2, res = sx._req(op, urllib.parse.urljoin(url, f.action), data=data, headers={"Referer": url}, timeout=60)
    if not sx._logged_in(url2, res):
        raise sx.SessionLost
    return res


def shinx_rows(body: str) -> list:
    """お見積履歴の画面 → [{no, date, name, size, qty, price, notes}](上から = 古い順)"""
    r: dict = {}
    for m in re.finditer(r'<input\b[^>]*name="ResultData\[(\d+)\]\.(\w+)"[^>]*>', body):
        v = re.search(r'value="([^"]*)"', m[0])
        r.setdefault(int(m[1]), {}).setdefault(m[2], html.unescape(v[1]).strip() if v else "")
    out = []
    for _, x in sorted(r.items()):
        if not x.get("OrderNo"):
            continue
        d = re.match(r"(\d{4})/(\d{1,2})/(\d{1,2})", x.get("MitsumoriDate") or "")
        out.append({"no": x["OrderNo"], "date": f"{d[1]}-{int(d[2]):02d}-{int(d[3]):02d}" if d else "", "name": _n(x.get("Zaishitsu")),
                    "size": _size(re.split(r"(?i)x", x.get("Size") or "")), "qty": _f(x.get("Inzu")), "price": _f(x.get("Tanka")),
                    "notes": (_n(x.get("OkyakusamaOrderNo")), _n(x.get("ShimukesakiOrderNo")))})
    return out


def _n(v) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(v or ""))).upper()


def _f(v):
    try:
        return round(float(str(v).replace(",", "").strip()), 2)
    except ValueError:
        return None


def _size(parts) -> tuple:
    return tuple(x for x in (_f(p) for p in parts or []) if x)            # 径の時の空き(0)は飛ばす


def shinx_match(items: list, rows: list) -> dict:
    """図面の見積と履歴の行を結び付ける。items = [(図面, 見積, ...)] → {items の番号: お見積No.}
    日付・材質・寸法・員数・単価が全部同じ行だけ。注番(図番・分類)を入れた見積は注番も同じ物。
    同じ条件が何行もある時: 注番があれば一番新しい行、無ければ数が同じ時だけ順番に当てる(分からない物は空のまま。まちがった番号は出さない)"""
    pool: dict = {}
    for x in rows:
        pool.setdefault((x["date"], x["name"], x["size"], x["qty"], x["price"], x["notes"]), []).append(x["no"])
    want: dict = {}
    for i, (_, it) in enumerate(items):
        nt = [_n(v) for v in (it.get("notes") or [])] + ["", ""]
        k = (str(it.get("at") or "")[:10], _n(it.get("name")), _size((it.get("cond") or {}).get("size") or str(it.get("spec") or "").split(" ")[-1].split("x")), _f(it.get("qty")), _f(it.get("unit_price")), (nt[0], nt[1]))
        want.setdefault(k, []).append(i)
    out = {}
    for k, idx in want.items():
        nos = sorted(set(pool.get(k) or []))
        idx.sort(key=lambda i: str(items[i][1].get("at") or ""))
        if len(nos) == len(idx):
            out.update(zip(idx, nos))
        elif nos and len(idx) == 1 and any(k[5]):
            out[idx[0]] = nos[-1]
    return out


def _shinx_all(d_from: str, d_to: str) -> list:
    """期間の履歴を全部(1回100行まで → 続きは番号で)"""
    rows, start = [], "0"
    for again in range(2):
        try:
            with sx._lock:
                op = sx._session()
                for _ in range(20):
                    got = shinx_rows(shinx_history(op, d_from, d_to, OrderNo_From=start, OrderNo_To="99999999999", OrderNo_Range="から", Order_Sort="昇順"))
                    new = [x for x in got if x["no"] not in {r["no"] for r in rows}]
                    rows += new
                    if len(got) < 100 or not new:
                        return rows
                    start = got[-1]["no"]
            return rows
        except sx.SessionLost:
            sx.reset_session()
            if again:
                raise
    return rows


def _tries() -> dict:
    try:
        return json.loads((OUT / "tries2.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _todo(sup: str, tries: dict) -> list:
    """番号がまだ無い見積 [(図面のファイル, 見積, 見積のキー)]。3回さがして無い物は、もうさがさない"""
    from . import store
    old = f"{datetime.now() - timedelta(days=KEEP_DAYS):%Y-%m-%d}"
    out = []
    for p, rec in store.load_many(store.iter_json("all"), cached=True):
        w = (rec.get("material_quote_web") or {}).get(sup) or {}
        k = w.get("confirmed") or ""
        it = (w.get("items") or {}).get(k) or {}
        if it.get("ok") and not it.get("web_no") and str(it.get("at") or "")[:10] >= old and tries.get(f"{p.stem}|{it.get('at')}", 0) < 3:
            out.append((p, it, k))
    return out


def _put(p, sup: str, k: str, at: str, no: str, lock) -> bool:
    from . import store
    with lock:
        q = store.here(p)
        rec = store.load(q)
        it = (((rec.get("material_quote_web") or {}).get(sup) or {}).get("items") or {}).get(k)
        if not it or it.get("at") != at or it.get("web_no"):              # さがしている間に取り直した
            return False
        it["web_no"] = no
        st = q.stat()
        store.save(q, rec)
        store.keep_mtime(q, st)                                           # 図面の「更新」ではない
    return True


def run_shinx(lock) -> int:
    if not sx.credential_status().get("found"):
        return 0
    tries = _tries()
    todo = _todo("shinx", tries)
    if not todo:
        return 0
    days = sorted(str(it["at"])[:10].replace("-", "/") for _, it, _ in todo)
    hit = shinx_match([(p, it) for p, it, _ in todo], _shinx_all(days[0], days[-1]))
    n = 0
    for i, (p, it, k) in enumerate(todo):
        if i in hit:
            n += _put(p, "shinx", k, it["at"], hit[i], lock)
        else:
            tries[f"{p.stem}|{it['at']}"] = tries.get(f"{p.stem}|{it['at']}", 0) + 1
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "tries2.json").write_text(json.dumps(dict(list(tries.items())[-3000:]), ensure_ascii=False), encoding="utf-8")
    print(f"シンクスの見積番号: {n}件を一覧に入れました" + (f"(履歴で見分けられない物 {len(todo) - len(hit)}件)" if len(todo) > len(hit) else ""))
    return n


def loop(lock) -> None:
    """10分ごとに、番号の無い見積があれば履歴を見て入れる。無ければ何もしない(材料屋のサイトも見に行かない)"""
    time.sleep(50)
    try:
        peek()
    except Exception as ex:  # noqa: BLE001
        print(f"見積番号の画面の写しが取れませんでした: {type(ex).__name__}: {str(ex)[:80]}")
    while True:
        wait = 600
        try:
            run_shinx(lock)
        except (OSError, sx.LoginError) as ex:                            # 通信・ログイン: 自動見積の方で知らせるので、ここでは静かに休む
            print(f"シンクスの見積番号は後でやり直します({type(ex).__name__}: {str(ex)[:60]})")
            wait = 3600
        except Exception as ex:  # noqa: BLE001
            print(f"[!] シンクスの見積番号が読めませんでした(アプリの修正が必要): {type(ex).__name__}: {str(ex)[:120]}")
            wait = 6 * 3600
        time.sleep(wait)


def hakudo_history(op, d_from: str, d_to: str) -> str:
    """白銅の見積り履歴を登録日で検索した画面(検索ボタンと同じ通信。日付は 20261224 の形)"""
    url, page = hw._req(op, hw.BASE + "/N1006/N1006_01", headers={"Referer": hw.QUOTE_PAGE})
    m = re.search(r'(?is)<form[^>]*name="N1006_01Form".*?</form>', page)
    f = hw._form(m[0]) if m else None
    if f is None or not {"TxTorokubFrom", "TxTorokubTo", "ChTorokubToday"} <= {k for k, _ in f.fields}:
        raise sx.PageError("白銅の見積り履歴の検索欄が見つかりません")
    tab = re.search(r'uniqueId\s*=\s*"([0-9a-f-]{20,})"', page)
    data, seen = [], set()
    for k, v in f.fields:
        if k == "ChTorokubToday":                                         # 「当日分」のチェックを外す
            if k in seen:
                continue
            v = "false"
        v = {"TxTorokubFrom": d_from, "TxTorokubTo": d_to, "TabId": tab[1] if tab else ""}.get(k, v)
        data.append((k, v))
        seen.add(k)
    go = re.search(r'(?is)<input[^>]*id="BT_SERCH"[^>]*formaction="([^"]+)"', m[0])       # 検索ボタンの送り先(フォームの送り先とは別)
    if not go:
        raise sx.PageError("白銅の見積り履歴の検索ボタンが見つかりません")
    _, res = hw._req(op, urllib.parse.urljoin(url, go[1]), data=urllib.parse.urlencode(data).encode("utf-8"),
                     headers={"Referer": url, "Origin": hw.BASE, "Content-Type": "application/x-www-form-urlencoded"}, timeout=60)
    return res


def peek() -> None:
    """白銅の履歴の画面の写しを1回だけ(版が同じ間)"""
    mark = OUT / "at.txt"
    if mark.exists() and mark.read_text(encoding="utf-8").split()[0] == str(PEEK_V):
        return
    OUT.mkdir(parents=True, exist_ok=True)
    msg = "ログインなし"
    with hw._lock:
        op, logged, _ = hw._session(mcfg().get("hakudo") or {})
        if logged:
            t = datetime.now()
            (OUT / "hakudo_history.html").write_text(sx._hide(hakudo_history(op, f"{t - timedelta(days=55):%Y%m%d}", f"{t:%Y%m%d}")), encoding="utf-8")
            msg = "取れた"
    mark.write_text(f"{PEEK_V} {datetime.now():%Y-%m-%dT%H:%M:%S} {msg}", encoding="utf-8")
