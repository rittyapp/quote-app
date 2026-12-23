"""【1】見積もり前 に直接(エクスプローラーなどで)入れたファイルを、自動で取り込む(2026-12-23 ユーザー指示。「一覧の更新」ボタンの代わり)

見回りから1分ごとに tick() を呼ぶ。コピーの途中の物を拾わないように:
- 【1】の中身が前の回と同じ(増えていない・大きさが変わっていない)になってから
- 開けて、移せて、PDF・ZIP は最後まで書けている物だけ。使用中の物があれば少し待ち、それでも使用中なら他だけ先に取り込む
取り込めずに残った物(壊れた PDF・同じ物が2つ目 など)は、ファイルが変わるまでもう触らない(同じ文を毎分出さない)。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Optional

from .ingest import IMAGE_EXT
from .paths import INBOX

KINDS = {".pdf", ".zip", *IMAGE_EXT}
WAIT_TICKS, FORCE_TICKS = 5, 15                      # 使用中の物を待つ回数(1分ごと)。15回で、使用中のままでも1度試す(だめなら取り込みの側が理由を出す)
_S: dict = {"seen": {}, "left": {}, "wait": 0}


def _snapshot(inbox: Path) -> dict:
    out = {}
    for d, _dirs, files in os.walk(inbox):
        for f in files:
            if os.path.splitext(f)[1].lower() in KINDS:
                p = Path(d) / f
                try:
                    st = p.stat()
                    out[p] = (st.st_size, st.st_mtime_ns)
                except OSError:
                    out[p] = None                    # いま動いている物
    return out


def _ready(p: Path) -> bool:
    try:
        os.rename(p, p)                              # Windows: 書き込み中・開いているファイルはここで断られる(名前は変わらない)
        with open(p, "rb") as f:
            n = f.seek(0, 2)
            f.seek(max(0, n - 1024))
            tail = f.read()
        return n > 0 and (p.suffix.lower() not in (".pdf", ".zip") or any(tail))      # 先に大きさだけ取るコピーの途中は、後ろが全部 0
    except OSError:
        return False


def tick(ingest: Callable[[set], dict], inbox: Path = INBOX) -> Optional[dict]:
    """取り込む時だけ ingest(飛ばすファイル) を呼び、その結果を返す"""
    now = _snapshot(inbox)
    if now != _S["seen"]:
        _S.update(seen=now, wait=0)
        return None                                  # 増えている途中かもしれない → 次の回にもう一度見る
    new = {p for p, sig in now.items() if _S["left"].get(p) != sig}
    if not new:
        return None
    busy = {p for p in new if not _ready(p)}
    if busy:
        _S["wait"] += 1
        if _S["wait"] < (FORCE_TICKS if busy == new else WAIT_TICKS):
            return None
    go = new if _S["wait"] >= FORCE_TICKS else new - busy
    r = ingest(set(now) - go)
    after = _snapshot(inbox)
    _S.update(seen=after, wait=0, left={p: s for p, s in after.items() if p not in busy})
    return r
