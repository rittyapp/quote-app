"""材料屋のWeb見積の番号(白銅の Web見積番号・シンクスの お見積No.)。

- 番号は見積の履歴の画面にある(2026-12-24 ユーザー指示: 一覧に番号も出す)。履歴は「見るだけ」。見積・再見積・注文・見積書の発行はしない
- シンクス: 履歴の行と図面の見積を、日付・材質・寸法・員数・単価・注番で結び付ける。白銅: 見積した後の画面に番号が入っている(hakudo_web.web_no)。
  前に取った分は、履歴の行と 日付・商品コード・寸法・員数・単価 で結び付ける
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
KEEP_DAYS = 2                                # 新しく取った見積だけ。過去の分は履歴から入れない(2026-12-24 ユーザー指示)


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
                    "size": _size(re.split(r"(?i)x", x.get("Size") or "")), "qty": _f(x.get("Inzu")), "price": _f(x.get("Tanka")), "total": _f(x.get("Kingaku")), "delivery": (x.get("HyojunNoki") or "").strip(), "center": (x.get("ShukkaCenter") or "").strip(),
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


def _pair(want: dict, pool: dict) -> dict:
    """同じ条件どうしを結び付ける。want = {条件: [(日時, 図面の番号)]}、pool = {条件: [見積の番号]} → {図面の番号: 見積の番号}
    同じ条件が履歴に何行もある時は、新しい方から当てる(取り直した図面が持っているのは最後の見積。条件も値段も同じ)。
    履歴の方が少ない時は、どの図面の物か分からないので空のまま"""
    out = {}
    for k, idx in want.items():
        nos = sorted(set(pool.get(k) or []))
        if len(nos) >= len(idx):
            out.update(zip([i for _, i in sorted(idx)], nos[-len(idx):]))
    return out


def shinx_match(items: list, rows: list) -> dict:
    """図面の見積と履歴の行を結び付ける。items = [(図面, 見積)] → {items の番号: お見積No.}
    日付・材質・寸法・員数・単価・注番(図番・分類)が全部同じ行だけ"""
    pool: dict = {}
    for x in rows:
        pool.setdefault((x["date"], x["name"], x["size"], x["qty"], x["price"], x["notes"]), []).append(x["no"])
    want: dict = {}
    for i, (_, it) in enumerate(items):
        nt = [_n(v) for v in (it.get("notes") or [])] + ["", ""]
        k = (str(it.get("at") or "")[:10], _n(it.get("name")), _size((it.get("cond") or {}).get("size") or str(it.get("spec") or "").split(" ")[-1].split("x")),
             _f(it.get("qty")), _f(it.get("unit_price")), (nt[0], nt[1]))
        want.setdefault(k, []).append((str(it.get("at") or ""), i))
    return _pair(want, pool)


def hakudo_rows(body: str) -> list:
    """白銅の見積り履歴の画面 → [{no, date, code, size, qty, price}]"""
    out = []
    for b in re.split(r'(?i)(?=<input[^>]*id="HD_MUKOFLG_)', body)[1:]:
        t = re.sub(r"\s+", " ", html.unescape(re.sub(r"(?s)<[^>]+>", " ", re.sub(r"(?is)<script.*?</script>", " ", b))))
        g = lambda p: (re.search(p, t) or ["", ""])[1]   # noqa: E731
        no, d = g(r"見積り番号：\s*W?\s*(\d{6,})"), re.search(r"見積り登録日：\s*(\d{4})年\s*(\d+)月\s*(\d+)日", t)
        if not no:
            continue
        out.append({"no": "W" + no, "date": f"{d[1]}-{int(d[2]):02d}-{int(d[3]):02d}" if d else "", "code": g(r"商品コード：\s*(\w+)"),
                    "size": _size(re.split(r"[xX×]", g(r"寸法mm\s*([\d.,xX×]+)"))), "qty": _f(g(r"員数\s*：\s*([\d,.]+)")), "price": _f(g(r"税抜単価：\s*([\d,.]+)"))})
    return out


def hakudo_match(items: list, rows: list) -> dict:
    """日付・商品コード・寸法・員数・単価が全部同じ行だけ"""
    pool: dict = {}
    for x in rows:
        pool.setdefault((x["date"], x["code"], x["size"], x["qty"], x["price"]), []).append(x["no"])
    want: dict = {}
    for i, (_, it) in enumerate(items):
        k = (str(it.get("at") or "")[:10], str(it.get("code") or ""), _size(re.split(r"[xX×]", str(it.get("size") or ""))), _f(it.get("qty")), _f(it.get("unit_price")))
        want.setdefault(k, []).append((str(it.get("at") or ""), i))
    return _pair(want, pool)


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
        return json.loads((OUT / "tries.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _tkey(p, it) -> str:
    return f"{p.stem}|{it.get('at')}"


def _todo(sup: str, tries: dict) -> list:
    """番号がまだ無い見積 [(図面のファイル, 見積, 見積のキー)]。3回さがして無い物は、もうさがさない"""
    from . import store
    old = f"{datetime.now() - timedelta(days=KEEP_DAYS):%Y-%m-%d}"
    out = []
    for p, rec in store.load_many(store.iter_json("all"), cached=True):
        for k, it in (((rec.get("material_quote_web") or {}).get(sup) or {}).get("items") or {}).items():
            if (it.get("ok") and it.get("logged_in") and not it.get("web_no") and str(it.get("at") or "")[:10] >= old
                    and tries.get(f"{sup}|{_tkey(p, it)}", 0) < 3):
                out.append((p, it, k))
    return out


def refresh(rec: dict) -> None:
    """一覧に出す控え(estimate の quote_options)にも番号を入れる。値段は変わらないので、計算はやり直さない(2026-12-24)"""
    from .estimate import material_quote_options
    m = (rec.get("estimate") or {}).get("material")
    if not isinstance(m, dict) or not m.get("quote_options"):
        return
    nos = {o["supplier"]: o.get("web_no") for o in material_quote_options(rec)}
    for o in m["quote_options"]:
        if nos.get(o.get("supplier")):
            o["web_no"] = nos[o["supplier"]]


def _put(p, sup: str, k: str, at: str, no: str, lock) -> bool:
    from . import store
    with lock:
        q = store.here(p)
        rec = store.load(q)
        it = (((rec.get("material_quote_web") or {}).get(sup) or {}).get("items") or {}).get(k)
        if not it or it.get("at") != at or it.get("web_no"):              # さがしている間に取り直した
            return False
        it["web_no"] = no
        refresh(rec)
        st = q.stat()
        store.save(q, rec)
        store.keep_mtime(q, st)                                           # 図面の「更新」ではない
    return True


def _hakudo_all(d_from: str, d_to: str) -> list:
    """期間の履歴を全部(検索 → 100件ずつページを送る。画面の「次へ」と同じ通信)"""
    with hw._lock:
        op, logged, _ = hw._session(mcfg().get("hakudo") or {})
        if not logged:
            return []
        body, tab = hakudo_history(op, d_from.replace("/", ""), d_to.replace("/", ""))
        rows = {x["no"]: x for x in hakudo_rows(body)}
        total = re.search(r"全\s*([\d,]+)\s*件", re.sub(r"<[^>]+>", "", body.split("DISP_NUMBER", 1)[-1])) or re.search(r"全(\d[\d,]*)件", re.sub(r"<[^>]+>|\s", "", body))
        n = int(total[1].replace(",", "")) if total else len(rows)
        shown, page = list(rows), 1
        while len(rows) < n and page <= 20:
            _, b = hw._req(op, hw.BASE + "/N1006/Page", headers={"Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest", "Referer": hw.BASE + "/N1006/N1006E01"},
                           data=json.dumps({"tabId": tab, "page": page, "mItrMeisaiList": shown, "valList": [False] * len(shown), "kensu": "100"}).encode("utf-8"), timeout=60)
            got = hakudo_rows(b)
            if not got:
                break
            shown = [x["no"] for x in got]
            rows.update((x["no"], x) for x in got)
            page += 1
        print(f"白銅の見積り履歴を見ました({len(rows)}件 / 全{n}件)")
    return list(rows.values())


SUPS = {"shinx": ("シンクス", lambda: sx.credential_status().get("found"), _shinx_all, shinx_match),
        "hakudo": ("白銅", lambda: hw.credential_status(mcfg().get("hakudo") or {}).get("found"), _hakudo_all, hakudo_match)}


def run(sup: str, lock) -> int:
    name, ready, fetch, match = SUPS[sup]
    if not ready():
        return 0
    tries = _tries()
    todo = _todo(sup, tries)
    if not todo:
        return 0
    days = sorted(str(it["at"])[:10].replace("-", "/") for _, it, _ in todo)
    hit, n = match([(p, it) for p, it, _ in todo], fetch(days[0], days[-1])), 0
    for i, (p, it, k) in enumerate(todo):
        if i in hit:
            n += _put(p, sup, k, it["at"], hit[i], lock)
        else:
            t = f"{sup}|{_tkey(p, it)}"
            tries[t] = tries.get(t, 0) + 1
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "tries.json").write_text(json.dumps(dict(list(tries.items())[-5000:]), ensure_ascii=False), encoding="utf-8")
    print(f"{name}の見積番号: {n}件を入れました" + (f"(履歴に同じ条件が見つからない物 {len(todo) - len(hit)}件)" if len(todo) > len(hit) else ""))
    return n


def loop(lock) -> None:
    """10分ごとに、番号の無い見積があれば履歴を見て入れる。無ければ何もしない(材料屋のサイトも見に行かない)"""
    time.sleep(50)
    rest = dict.fromkeys(SUPS, 0.0)
    while True:
        for sup, (name, *_) in SUPS.items():
            if rest[sup] > time.time():
                continue
            try:
                run(sup, lock)
            except (OSError, sx.LoginError, hw.LoginError, sx.SessionLost) as ex:      # 通信・ログイン: 自動見積の方で知らせるので、ここでは静かに休む
                print(f"{name}の見積番号は後でやり直します({type(ex).__name__}: {str(ex)[:60]})")
                rest[sup] = time.time() + 3600
            except Exception as ex:  # noqa: BLE001
                print(f"[!] {name}の見積番号が読めませんでした(アプリの修正が必要): {type(ex).__name__}: {str(ex)[:120]}")
                rest[sup] = time.time() + 6 * 3600
        time.sleep(600)


def hakudo_history(op, d_from: str, d_to: str) -> tuple:
    """白銅の見積り履歴を登録日で検索した画面(検索ボタンと同じ通信。日付は 20261224 の形)→ (画面, タブの印)。
    注文・再見積・削除のボタンの送り先は使わない"""
    url, page = hw._req(op, hw.BASE + "/N1006/N1006_01", headers={"Referer": hw.QUOTE_PAGE})
    m = re.search(r'(?is)<form[^>]*name="N1006_01Form".*?</form>', page)
    f = hw._form(m[0]) if m else None
    if f is None or not {"TxTorokubFrom", "TxTorokubTo", "ChTorokubToday"} <= {k for k, _ in f.fields}:
        raise sx.PageError("白銅の見積り履歴の検索欄が見つかりません")
    tab = re.search(r'uniqueId\s*=\s*"([0-9a-f-]{20,})"', page)
    data, seen = [], set()
    for k, v in f.fields:
        if k.startswith("Ch"):                                            # 「当日分」は外す・「印刷・注文済み」「有効期限切れ」も出す
            if k in seen:
                continue
            v = "false" if k == "ChTorokubToday" else "true" if k in ("ChInsatsuzumi", "ChYukoKigengai") else v
        v = {"TxTorokubFrom": d_from, "TxTorokubTo": d_to, "TabId": tab[1] if tab else ""}.get(k, v)
        data.append((k, v))
        seen.add(k)
    go = re.search(r'(?is)<input[^>]*id="BT_SERCH"[^>]*formaction="([^"]+)"', m[0])       # 検索ボタンの送り先(フォームの送り先とは別)
    if not go:
        raise sx.PageError("白銅の見積り履歴の検索ボタンが見つかりません")
    _, res = hw._req(op, urllib.parse.urljoin(url, go[1]), data=urllib.parse.urlencode(data).encode("utf-8"),
                     headers={"Referer": url, "Origin": hw.BASE, "Content-Type": "application/x-www-form-urlencoded"}, timeout=60)
    return res, tab[1] if tab else ""
