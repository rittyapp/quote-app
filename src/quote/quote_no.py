"""材料屋のWeb見積の番号(白銅の Web見積番号・シンクスの お見積No.)。

- 番号は見積の履歴の画面にある(2026-12-24 ユーザー指示: 一覧に番号も出す)。履歴は「見るだけ」。見積・再見積・注文・見積書の発行はしない
- peek(): 履歴の画面の写しを .cache/quote_no に1回だけ置く(画面の作りを調べる・変わった時に直すため。社外には出さない)
"""
from __future__ import annotations

import re
import time
import urllib.parse
from datetime import datetime, timedelta

from . import hakudo_web as hw, shinx_web as sx
from .material_quote import config as mcfg

OUT = sx.CACHE / "quote_no"
PEEK_V = 1                                   # 写しの取り方を変えたら上げる(もう一度だけ取る)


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


def _peek_shinx() -> list:
    if not sx.credential_status().get("found"):
        return []
    with sx._lock:
        op = sx._session()
        t = datetime.now()
        res = shinx_history(op, f"{t - timedelta(days=2):%Y/%m/%d}", f"{t:%Y/%m/%d}")
    (OUT / "shinx_history.html").write_text(sx._hide(res), encoding="utf-8")
    return ["シンクス"]


def _peek_hakudo() -> list:
    with hw._lock:
        op, logged, _ = hw._session(mcfg().get("hakudo") or {})
        if not logged:
            return []
        url, page = hw._req(op, hw.QUOTE_PAGE)
        (OUT / "hakudo_quote.html").write_text(sx._hide(page), encoding="utf-8")
        got = 0
        links = {urllib.parse.urljoin(url, h) for h, t in re.findall(r'(?is)<a\b[^>]*href="([^"#]+)"[^>]*>(.*?)</a>', page)
                 if "履歴" in t and "見積" in t}
        for u in sorted(links)[:3]:
            if not u.startswith(hw.BASE + "/N"):
                continue
            _, b = hw._req(op, u, headers={"Referer": url})
            (OUT / ("hakudo_" + re.sub(r"\W+", "_", urllib.parse.urlsplit(u).path).strip("_") + ".html")).write_text(sx._hide(b), encoding="utf-8")
            got += 1
    return ["白銅"] if got else []


def peek() -> None:
    """1回だけ(版が同じ間)。失敗しても次の起動でやり直すだけで、見積には影響しない"""
    time.sleep(40)
    mark = OUT / "at.txt"
    try:
        if mark.exists() and mark.read_text(encoding="utf-8").split()[0] == str(PEEK_V):
            return
        OUT.mkdir(parents=True, exist_ok=True)
        got, bad = [], []
        for nm, fn in (("シンクス", _peek_shinx), ("白銅", _peek_hakudo)):
            try:
                got += fn()
            except Exception as ex:  # noqa: BLE001
                bad.append(f"{nm}: {type(ex).__name__} {str(ex)[:80]}")
        mark.write_text(f"{PEEK_V} {datetime.now():%Y-%m-%dT%H:%M:%S} 取れた={'・'.join(got) or 'なし'} 取れず={' / '.join(bad) or 'なし'}", encoding="utf-8")
        print(f"見積番号の画面を確かめました(取れた: {'・'.join(got) or 'なし'})" + (f" 取れず: {' / '.join(bad)}" if bad else ""))
    except OSError:
        pass
