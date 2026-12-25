"""図面をどの PC から入れたか(2026-12-25 ユーザー指示)。一覧の「自分の図面のみ」と「入力PC」の列に使う

- 残すのは PC名(引けない PC だけ IP)。だれの PC か(使っている人)は、常駐モニターの「接続PC」の名前を表示の時に引く → 名前を変えれば一覧も変わる
- サーバーPC自身は、localhost でも LAN のアドレスでも同じ1台として残す
- db/input_pc.json: wait = 【1】に置いた物(まだ取り込んでいない) / map = 取り込んだフォルダ → PC(同じ図面を2人が入れたら2つ)
- 【1】のフォルダに直接置いた物・記録を始める前の図面は「記録なし」(だれの一覧にも出す。どこにも出ない図面を作らないため)"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from .paths import DATA, INBOX

FILE = DATA / "db" / "input_pc.json"
_LOCK = threading.RLock()
_S: dict = {"mt": None, "d": None}


def _load() -> dict:
    try:
        mt = FILE.stat().st_mtime_ns
    except OSError:
        mt = None
    if _S["d"] is None or mt != _S["mt"]:
        try:
            d = json.loads(FILE.read_text(encoding="utf-8")) if mt else {}
        except (OSError, ValueError) as ex:
            print(f"入力PC の記録が読めないので、新しく作ります(図面には影響しません): {ex}")
            d = {}
        _S.update(mt=mt, d={"wait": dict(d.get("wait") or {}), "map": dict(d.get("map") or {}), "filled": bool(d.get("filled"))})
    return _S["d"]


def _save() -> None:
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(_S["d"], ensure_ascii=False, indent=0), encoding="utf-8")
    tmp.replace(FILE)
    _S["mt"] = FILE.stat().st_mtime_ns


def _k(p: Path) -> str:
    try:
        return Path(p).relative_to(INBOX).as_posix().lower()
    except ValueError:
        return Path(p).as_posix().lower()


def key(ip: str, local: bool) -> str:
    from . import access_log as al
    return al.name_of("127.0.0.1" if local else ip)


def waiting(p: Path, pc: str) -> None:
    """【1】に置いた(まだ取り込んでいない)"""
    with _LOCK:
        d = _load()
        old = (datetime.now() - timedelta(days=7)).isoformat(timespec="seconds")
        d["wait"] = {k: v for k, v in d["wait"].items() if v[1] > old}
        d["wait"][_k(p)] = [pc, datetime.now().isoformat(timespec="seconds")]
        _save()


def who(p: Path) -> Optional[str]:
    with _LOCK:
        return (_load()["wait"].get(_k(p)) or [None])[0]


def carry(src: Path, dst: Path) -> None:
    """ZIP の中の PDF・画像から作った PDF に引き継ぐ"""
    pc = who(src)
    if pc:
        waiting(dst, pc)


def put(stem: str, pc: Optional[str], src: Optional[Path] = None) -> None:
    """取り込んだフォルダ(ページIDの _p001 より前)に PC を残す"""
    with _LOCK:
        d = _load()
        gone = d["wait"].pop(_k(src), None) if src is not None else None
        if pc and pc not in d["map"].setdefault(stem, []):
            d["map"][stem].append(pc)
        elif not gone:
            return
        _save()


def view(me: str) -> dict:
    """画面用: このPC / PC → 使っている人 / 取り込んだフォルダ → PC"""
    from . import access_log as al
    srv, names = al.name_of("127.0.0.1"), {}
    for r in al.known():
        if r.get("user"):
            names[r["key"]] = r["user"]
            names.setdefault(r.get("pc") or r["key"], r["user"])
    with _LOCK:
        return {"me": me, "server": srv, "names": names, "map": dict(_load()["map"])}


def fill_from_log(stems: dict, is_local) -> int:
    """記録を始める前の図面: 残っている操作の記録(7日分)と、ファイル名・時刻が合う物だけ埋める(1回だけ)。stems = {フォルダ: 入力日時}"""
    from . import access_log as al
    with _LOCK:
        d = _load()
        if d["filled"]:
            return 0
        ev = []
        for f in sorted(al.LOG_DIR.glob("*.jsonl")) if al.LOG_DIR.exists() else []:
            for ln in f.read_text(encoding="utf-8", errors="replace").splitlines():
                if '"/api/upload"' in ln:
                    try:
                        e = json.loads(ln)
                        ev.append((datetime.fromisoformat(e["at"]), Path(str(e.get("detail") or "")).stem, key(e["ip"], True) if is_local(e["ip"]) else e.get("pc") or e["ip"]))
                    except (ValueError, KeyError):
                        continue
        n = 0
        for stem, at in stems.items():
            try:
                t = datetime.fromisoformat(str(at)[:19])
            except ValueError:
                continue
            hit = {pc for e, name, pc in ev if name and (stem == name or stem.startswith(name + "_")) and timedelta(0) <= t - e.replace(tzinfo=None) <= timedelta(minutes=30)}
            if len(hit) == 1 and stem not in d["map"]:
                d["map"][stem] = list(hit)
                n += 1
        d["filled"] = True
        _save()
    return n
