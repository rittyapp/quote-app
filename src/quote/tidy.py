"""解析AIの作業用の片付け(2026-12-23 ユーザー指示「自動かたづけを作って消すように」)

解析AIは 【2】\\<フォルダ>\\_作業用 に、読み取りメモ(_facts.json)・下読み(_page.md)・拡大画像を置く。値は図面のデータに入れた後なので、
使い終わった物を1日1回、だれも操作していない時に消す:
- 【3】\\<フォルダ>\\_作業用 の中身と、そのフォルダ。同じフォルダが【2】にまだある(解析中)なら、終わるまで触らない
- 【2】の抜け殻(空、または _作業用 だけのフォルダ。解析中に SKIP・削除した後に AI が書くとできる)
消さない物: 図面・見積・解析結果・_original、最後の書き込みから1日たっていない物、AI が作る種類(KINDS)でない物、_作業用 の中のフォルダ。
"""
from __future__ import annotations

import json
import os
import socket
import time
from datetime import datetime

from .paths import CACHE, DONE, WORK

NAME = "_作業用"
KINDS = {".json", ".md", ".txt", ".png", ".jpg", ".jpeg", ".py"}
KEEP_SEC = 24 * 3600
_LAST = {"at": ""}


def _entries(path) -> list:
    try:
        with os.scandir(path) as it:
            return list(it)
    except OSError:                     # 無い・使用中 → 次の日に
        return []


def _clear(path, old: float) -> tuple:
    """_作業用 の中の、使い終わった物だけを消す。空になればフォルダも消す。(消したファイル数, フォルダも消えたか)"""
    n = 0
    for e in _entries(path):
        try:
            if e.is_file(follow_symlinks=False) and os.path.splitext(e.name)[1].lower() in KINDS and e.stat().st_mtime < old:
                os.unlink(e.path)
                n += 1
        except OSError:
            continue
    return n, _rmdir(path)


def _rmdir(path) -> bool:
    try:
        os.rmdir(path)                  # 中に何か残っていれば消えない
        return True
    except OSError:
        return False


def run(idle=None) -> dict:
    """片付ける。途中でだれかが使い始めたら、空くまで待つ"""
    old = time.time() - KEEP_SEC
    files = folders = 0

    def wait():
        while idle and not idle():
            time.sleep(30)

    for d in _entries(WORK):            # 【2】の抜け殻
        wait()
        try:
            if not d.is_dir(follow_symlinks=False) or d.stat().st_mtime >= old:
                continue
        except OSError:
            continue
        inside = _entries(d.path)
        if any(e.name != NAME for e in inside):
            continue                    # 図面や元のPDFがある
        n = _clear(inside[0].path, old)[0] if inside else 0
        files += n
        folders += _rmdir(d.path)
    busy = {d.name for d in _entries(WORK)}
    for d in _entries(DONE):
        wait()
        if d.name in busy or os.path.isdir(WORK / d.name):
            continue
        w = os.path.join(d.path, NAME)
        if os.path.isdir(w) and not os.path.islink(w):
            n, gone = _clear(w, old)
            files += n
            folders += gone
    return {"files": files, "folders": folders}


def _file():
    return CACHE / f"tidy_{socket.gethostname()}.json"


def _done_today() -> bool:
    if not _LAST["at"]:
        try:
            _LAST["at"] = str(json.loads(_file().read_text(encoding="utf-8")).get("at") or "")
        except (OSError, ValueError, AttributeError):
            pass
    return _LAST["at"][:10] == datetime.now().date().isoformat()


def daily_loop(idle, wait: float = 60) -> None:
    """1日1回、だれも操作していない時だけ片付ける"""
    while True:
        time.sleep(wait)
        try:
            if _done_today() or not idle():
                continue
            r = run(idle)
            _LAST["at"] = datetime.now().isoformat(timespec="seconds")
            if r["files"] or r["folders"]:
                print(f"解析AIの作業用の片付け: 使い終わった一時ファイル {r['files']} 個と、空になったフォルダ {r['folders']} 個を消しました(図面・見積はそのまま)")
            try:
                _file().parent.mkdir(parents=True, exist_ok=True)
                _file().write_text(json.dumps(dict(r, at=_LAST["at"])), encoding="utf-8")
            except OSError:
                pass                    # 残せなくても、起動している間は1日1回
        except Exception as ex:  # noqa: BLE001
            print(f"解析AIの作業用の片付けで失敗(アプリの修正が必要): {type(ex).__name__}: {ex}")
            time.sleep(3600)
