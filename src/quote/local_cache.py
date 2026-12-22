r"""サーバー PC のディスク(SSD)に置く画像の控え(2026-12-22 ユーザー指示)

データが NAS にある時だけ使う(同じ PC のディスクにある人は、控えても速くならないので使わない)。
置く物: 図面のページの画像・PDF、縮小画像、拡大画像。**どれも NAS の正本から作り直せる物だけ**。フォルダごと消しても困らない。

たまり続けない決まり:
  - 全部で LIMIT(3GB)まで。超えたら、長く使っていない物から消して 9割まで減らす(図面データの控え 数十MB と合わせても 4GB 以下)
  - KEEP_DAYS(90日)使っていない物は消す。前に使っていた場所(NAS の引っ越しなど)の控えも、90日使っていなければ消す
  - ディスクの空きが FREE_MIN(10GB)より少ない時は、新しく置かず、控えを半分に減らす
  - 消すのは、このフォルダの中の、この部品が付けた名前のファイルだけ
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from .paths import BASE

LIMIT = 3 * 1024 ** 3
KEEP_DAYS = 90
FREE_MIN = 10 * 1024 ** 3
MAX_FILE = 60 * 1024 ** 2
_NAME = re.compile(r"^([0-9a-f]{24})_([0-9a-f]+)_([0-9a-f]+)\.bin$")
_lock = threading.RLock()
_items: dict = {}                 # 鍵 -> [ファイル名, 大きさ, 最後に使った時刻]
_total = 0
_on = False
_low = False
_err = ""
STATS = {"hit": 0, "miss": 0, "removed": 0}


def on_nas(p: Path = BASE) -> bool:
    """データが NAS(ネットワークの場所)にあるか"""
    if os.environ.get("QUOTE_FORCE_NAS") == "1":       # 試験用
        return True
    if sys.platform != "win32":
        return False
    s = str(p)
    if s.startswith("\\\\"):
        return not s.startswith("\\\\?\\") or s.upper().startswith("\\\\?\\UNC\\")
    try:
        import ctypes
        return ctypes.windll.kernel32.GetDriveTypeW(os.path.splitdrive(s)[0] + "\\") == 4      # DRIVE_REMOTE
    except Exception:  # noqa: BLE001
        return False


def root() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "自動見積もり"


def base_id() -> str:
    return hashlib.sha1(str(BASE).lower().encode("utf-8")).hexdigest()[:10]


def folder() -> Path:
    return root() / f"画像の控え_{base_id()}"


def _key(kind: str, rel: str) -> str:
    return hashlib.sha1(f"{kind}|{rel}".replace("\\", "/").lower().encode("utf-8")).hexdigest()[:24]


def on() -> bool:
    return _on


def start() -> None:
    """起動時に1回。NAS でなければ何もしない"""
    global _on, _total, _err
    if _on or not on_nas():
        return
    d = folder()
    try:
        d.mkdir(parents=True, exist_ok=True)
        n = 0
        with _lock:
            _items.clear()
            for e in os.scandir(d):
                m = _NAME.match(e.name)
                if e.name.endswith(".tmp"):                    # 書いている途中で止まった物
                    _rm(d / e.name)
                    continue
                if not m or not e.is_file():
                    continue
                st = e.stat()
                old = _items.get(m.group(1))
                if old:                                        # 同じ図面の古い版
                    _rm(d / (old[0] if old[2] <= st.st_mtime else e.name))
                    if old[2] > st.st_mtime:
                        continue
                    n -= old[1]
                _items[m.group(1)] = [e.name, st.st_size, st.st_mtime]
                n += st.st_size
            _total = n
        _on = True
        tidy()
        _drop_old_places()
    except OSError as ex:
        _err = f"{type(ex).__name__}: {ex}"
        print(f"画像の控えをこの PC のディスクに作れません(動作はします。画像は毎回 NAS から読みます): {_err}")


def _rm(p: Path) -> bool:
    try:
        p.unlink()
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return False


def _drop_old_places() -> None:
    """前に使っていた場所の控え(90日使っていない物)を消す"""
    now, me = time.time(), base_id()
    for e in os.scandir(root()):
        m = re.match(r"^(?:画像の控え|図面の控え)_([0-9a-f]{10})(?:\.db(?:-wal|-shm)?)?$", e.name)
        if not m or m.group(1) == me:
            continue
        try:
            if e.is_dir(follow_symlinks=False):
                newest = max([x.stat().st_mtime for x in os.scandir(e.path)] or [e.stat().st_mtime])
                if now - newest > KEEP_DAYS * 86400:
                    shutil.rmtree(e.path, ignore_errors=True)
            elif now - e.stat().st_mtime > KEEP_DAYS * 86400:
                _rm(Path(e.path))
        except OSError:
            pass


def get(kind: str, rel: str, sig: tuple) -> Optional[bytes]:
    """控え。無い・正本と時刻か大きさが違う時は None"""
    if not _on:
        return None
    k = _key(kind, rel)
    want = f"{k}_{sig[0]:x}_{sig[1]:x}.bin"
    with _lock:
        it = _items.get(k)
        if not it or it[0] != want:
            STATS["miss"] += 1
            return None
        now, touch = time.time(), time.time() - it[2] > 3600
        it[2] = now
    f = folder() / want
    try:
        data = f.read_bytes()
        if len(data) != it[1]:
            raise OSError("大きさが違う")
        if touch:                                            # 「最後に使った時刻」(1時間に1回だけ書く)
            os.utime(f, (now, now))
        STATS["hit"] += 1
        return data
    except OSError:                                          # 人が消した・壊れた → 作り直す
        _forget(k)
        _rm(f)
        STATS["miss"] += 1
        return None


def _forget(k: str) -> None:
    global _total
    with _lock:
        it = _items.pop(k, None)
        if it:
            _total -= it[1]


def put(kind: str, rel: str, sig: tuple, data: bytes) -> None:
    global _total, _err
    if not _on or _low or not data or len(data) > MAX_FILE:
        return
    k = _key(kind, rel)
    name = f"{k}_{sig[0]:x}_{sig[1]:x}.bin"
    d = folder()
    tmp = d / f"{k}_{threading.get_ident():x}.tmp"
    try:
        d.mkdir(parents=True, exist_ok=True)                 # 使っている間に人がフォルダを消しても作り直す
        tmp.write_bytes(data)
        os.replace(tmp, d / name)
    except OSError as ex:
        _rm(tmp)
        if not _err:
            _err = f"{type(ex).__name__}: {ex}"
            print(f"画像の控えを書けません(動作はします。PC の空き容量を確認): {_err}")
        return
    _err = ""
    with _lock:
        old = _items.get(k)
        if old:
            _total -= old[1]
            if old[0] != name:
                _rm(d / old[0])
        _items[k] = [name, len(data), time.time()]
        _total += len(data)
        over = _total > LIMIT
    if over:
        tidy()


def tidy() -> None:
    """古い物・多すぎる分を消す(起動時・1時間ごと・上限を超えた時)"""
    global _total, _low
    if not _on:
        return
    d, now = folder(), time.time()
    try:
        _low = shutil.disk_usage(d).free < FREE_MIN
    except OSError:
        _low = False
    with _lock:
        order = sorted(_items.items(), key=lambda x: x[1][2])            # 長く使っていない順
        goal = LIMIT * 0.9 if _total > LIMIT else LIMIT
        if _low:
            goal = min(goal, _total / 2)
        for k, it in order:
            if now - it[2] <= KEEP_DAYS * 86400 and _total <= goal:
                break
            if _rm(d / it[0]):
                _items.pop(k, None)
                _total -= it[1]
                STATS["removed"] += 1


def clear() -> None:
    with _lock:
        for k, it in list(_items.items()):
            _rm(folder() / it[0])
            _forget(k)


def stats() -> dict:
    with _lock:
        return {"on": _on, "files": len(_items), "mb": round(_total / 1024 ** 2), "limit_mb": round(LIMIT / 1024 ** 2), "low_disk": _low,
                "error": _err, "folder": str(folder()) if _on else "", **STATS}


# ───────── 先に控えておく(新しい図面) ─────────
def warm(paths: list, idle, pause: float = 0.3) -> int:
    """新しい図面の画像を、だれも使っていない間に少しずつ控えておく(初めて開く時も速い)。idle() が False になったらやめる"""
    n = 0
    for p in paths:
        if not _on or _low or not idle():
            break
        f = p.with_suffix(".png")
        try:
            st = f.stat()
            sig, rel = (st.st_mtime_ns, st.st_size), f"{f.parent.name}/{f.name}"
            with _lock:
                it = _items.get(_key("page", rel))
            if it and it[0].endswith(f"_{sig[0]:x}_{sig[1]:x}.bin"):
                continue
            put("page", rel, sig, f.read_bytes())
            n += 1
        except OSError:
            continue
        time.sleep(pause)
    return n
