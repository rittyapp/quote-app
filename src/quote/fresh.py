"""小さな共通部品: 設定ファイルの更新時刻を短い間だけ覚える(2026-12-22)。

一覧の1行ごとに NAS へ「更新時刻はいつ?」と聞くと、836件で何千回にもなる。見積アプリの中(TTL > 0)では数秒の間は前の答えを使う。
アプリ自身が書いた時は forget() で忘れさせるので、自分の保存はすぐ効く。run.py などアプリの外では TTL = 0(毎回聞く)。"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Optional

TTL = 0.0
_M: dict = {}


def mtime_ns(path) -> Optional[int]:
    """更新時刻。無い・読めない時は None"""
    k = str(path)
    c = _M.get(k)
    now = time.monotonic()
    if c and TTL and now - c[0] < TTL:
        return c[1]
    try:
        v = Path(path).stat().st_mtime_ns
    except OSError:
        v = None
    _M[k] = (now, v)
    return v


def forget(path) -> None:
    _M.pop(str(path), None)


_Y: dict = {}


def yaml_load(path, often: bool = False):
    """設定の yaml。更新時刻・大きさが同じなら前に読んだ物の写しを返す(NAS から読み直し・解釈し直しをしない)。
    often=True: 全図面のループの中から呼ぶ所用。アプリの中では3秒の間、更新時刻も聞き直さない(アプリが書かない設定だけに使う)"""
    import pickle
    import yaml
    p = Path(path)
    k = str(p)
    if often and TTL and k in _Y and time.monotonic() - _Y[k][2] < TTL:
        return pickle.loads(_Y[k][1])
    st = p.stat()
    sig = (st.st_mtime_ns, st.st_size)
    c = _Y.get(k)
    if not c or c[0] != sig:
        c = (sig, pickle.dumps(yaml.safe_load(p.read_text(encoding="utf-8")), 4))
    _Y[k] = c = (c[0], c[1], time.monotonic())
    return pickle.loads(c[1])                     # 写し(呼んだ所が書き換えても、控えは変わらない)
