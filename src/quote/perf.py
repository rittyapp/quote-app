"""速さの記録(2026-12-21 ユーザー指示「重くなっていないか・NAS が遅いだけではないか見て」)

- 画面からの要求ごとにかかった時間を数える(パスごとの回数・平均・最大)。SLOW_SEC を超えた物も画面の表にだけ残す(記録には出さない。2026-12-23)
- NAS とこの PC のディスクの速さは、1日1回、だれも操作していない時だけ測る(起動し直しても同じ日には測らない。2026-12-23 ユーザー指示)
常駐モニター「サーバーとネットワーク」の「速さ」に出す(/api/server/perf)。
"""
from __future__ import annotations

import os
import tempfile
import threading
import time
from datetime import datetime

from .paths import DATA, DONE, WORK

SLOW_SEC = 2.0
_LOCK = threading.Lock()
_STATS: dict = {}          # "GET /api/facts" -> [回数, 合計秒, 最大秒, 最大の時刻]
_SLOW: list = []           # 最近の遅い要求(新しい順 30件)
SPEED: dict = {}           # 起動時の速さの確認の結果


def note(method: str, path: str, sec: float) -> None:
    p = (path or "").split("?")[0]
    if p.startswith(("/work/", "/done/", "/hires/", "/out/", "/archive/")):
        p = "/" + p.split("/")[1] + "/(図面の画像・ファイル)"
    k = f"{method} {p}"
    now = datetime.now().isoformat(timespec="seconds")
    with _LOCK:
        s = _STATS.setdefault(k, [0, 0.0, 0.0, ""])
        s[0] += 1
        s[1] += sec
        if sec > s[2]:
            s[2], s[3] = sec, now
        if sec >= SLOW_SEC:
            _SLOW.insert(0, {"at": now, "what": k, "sec": round(sec, 2)})
            del _SLOW[30:]


def stats() -> dict:
    with _LOCK:
        rows = [{"what": k, "n": v[0], "avg": round(v[1] / v[0], 3), "max": round(v[2], 2), "max_at": v[3]} for k, v in _STATS.items()]
        slow = list(_SLOW)
    rows.sort(key=lambda r: r["avg"] * r["n"], reverse=True)     # 合計でいちばん時間を使っている順
    from . import local_cache, page_index
    return {"top": rows[:25], "slow": slow, "speed": SPEED, "slow_sec": SLOW_SEC, "index": page_index.stats(), "images": local_cache.stats()}


def _t(fn):
    t = time.perf_counter()
    r = fn()
    return time.perf_counter() - t, r


def _speed_file():
    import socket
    from .paths import CACHE
    return CACHE / f"speed_check_{socket.gethostname()}.json"          # NAS を2台で共有していても別々に


def _save_speed() -> None:
    import json
    try:
        f = _speed_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(SPEED, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass                                      # 残せなくても、起動している間は SPEED で1日1回になる


def _load_speed() -> None:
    import json
    try:
        d = json.loads(_speed_file().read_text(encoding="utf-8"))
        if isinstance(d, dict) and d.get("at"):
            SPEED.update(d)
    except (OSError, ValueError):
        pass


def checked_today() -> bool:
    return str(SPEED.get("at") or "")[:10] == datetime.now().date().isoformat()


def daily_loop(idle, wait: float = 60) -> None:
    """1日1回、だれも操作していない時だけ測る。idle() は今が何もしていない時か"""
    _load_speed()
    while True:
        time.sleep(wait)
        try:
            if not checked_today() and idle():
                speed_check()
        except Exception as ex:  # noqa: BLE001
            print(f"速さの確認で失敗(アプリの修正が必要): {type(ex).__name__}: {ex}")
            time.sleep(3600)


def speed_check() -> dict:
    """NAS(データの場所)とこの PC の一時フォルダで、一覧・読み込み・書き込みの時間を比べる"""
    out: dict = {"at": datetime.now().isoformat(timespec="seconds"), "data": str(DATA)}
    try:
        tw, w = _t(lambda: list(WORK.glob("*/*_p*.json")) if WORK.exists() else [])
        # 【3】は一部のフォルダだけ開いて測る(2026-12-22: 前は全フォルダを開いていて、測ること自体が NAS を17秒ふさいでいた)
        dirs = [e.path for e in os.scandir(DONE) if e.is_dir()] if DONE.exists() else []
        some = dirs[:: max(1, len(dirs) // 30)][:30]
        td, d = _t(lambda: [p for x in some for p in type(DATA)(x).glob("*_p*.json")])
        out.update(list_work_sec=round(tw, 2), work_files=len(w), folder_ms=round(td / max(1, len(some)) * 1000), done_folders=len(dirs))
        sample = (w + d)[:30]
        tr, nb = _t(lambda: sum(len(p.read_bytes()) for p in sample))
        out.update(read_sec=round(tr, 2), read_files=len(sample), read_kb=round(nb / 1024))

        def wtest(folder):
            folder.mkdir(parents=True, exist_ok=True)
            f = folder / f"_速さの確認_{os.getpid()}.tmp"
            t = time.perf_counter()
            for _ in range(5):
                f.write_bytes(b"x" * 50_000)
                f.read_bytes()
            f.unlink()
            return round((time.perf_counter() - t) / 5, 3)
        out["nas_write_sec"] = wtest(DATA / "_作業用一時ファイル")
        out["local_write_sec"] = wtest(type(DATA)(tempfile.gettempdir()))
    except Exception as ex:  # noqa: BLE001
        out["error"] = str(ex)
    SPEED.clear()
    SPEED.update(out)
    _save_speed()
    if out.get("error"):
        print(f"速さの確認ができませんでした(データの場所を確認): {out['error']}")
    else:
        slow = out["nas_write_sec"] > 0.3 or out["read_sec"] > 3 or out["folder_ms"] > 15
        print(f"速さの確認: 【2】の一覧 {out['list_work_sec']}秒({out['work_files']}件)・【3】のフォルダを開く 1つ {out['folder_ms']}ミリ秒(全部で {out['done_folders']})・"
              f"JSON {out['read_files']}件の読み込み {out['read_sec']}秒 ・ 1回の読み書き NAS {out['nas_write_sec']}秒 / このPC {out['local_write_sec']}秒"
              + ("  ← NAS が遅めです(NAS・LANケーブル・ハブの確認)" if slow else ""))
    return out


# ───────── PC ごとの速さ(2026-12-21 ユーザー指示: 各 PC が1日1回、何もしていない時に自動で測ってサーバーへ送る) ─────────
REPORTS = DATA / "db" / "speed_reports.jsonl"
_BLOB = os.urandom(1024 * 1024)          # 回線の速さを測るための 1MB(NAS は通さない)


def blob(kb: int) -> bytes:
    kb = max(64, min(int(kb or 1024), 4096))
    n = kb * 1024
    return (_BLOB * (n // len(_BLOB) + 1))[:n]


def nas_probe() -> dict:
    """サーバーが NAS から図面の JSON を読む時間(PC が測る時に、その時のサーバー側の値として一緒に残す)"""
    try:
        from . import page_index
        files = (page_index.paths("done") if page_index.on() else list(DONE.glob("*/*_p*.json")) if DONE.exists() else [])[-20:] or (list(WORK.glob("*/*_p*.json")) if WORK.exists() else [])[:20]
        t = time.perf_counter()
        kb = sum(len(p.read_bytes()) for p in files) / 1024
        return {"nas_read_sec": round(time.perf_counter() - t, 3), "nas_files": len(files), "nas_kb": round(kb)}
    except Exception as ex:  # noqa: BLE001
        return {"nas_error": str(ex)}


def client_done(ip: str) -> bool:
    """この PC は今日もう測ったか(ブラウザを替えても1日1回)"""
    today = datetime.now().date().isoformat()
    return any(r.get("ip") == ip and r["at"][:10] == today for r in reports(2))


def report(ip: str, pc: str, b: dict) -> dict:
    keys = ("ping_ms", "down_mbps", "down_kb", "img_sec", "img_kb", "nas_sec_client", "nas_read_sec", "nas_files", "nas_kb", "page_load_sec", "ua")
    row = {"at": datetime.now().isoformat(timespec="seconds"), "ip": ip, "pc": pc, **{k: b.get(k) for k in keys if b.get(k) is not None}}
    try:
        import json
        REPORTS.parent.mkdir(parents=True, exist_ok=True)
        with REPORTS.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError as ex:
        return {"ok": False, "error": str(ex)}
    return {"ok": True}


def reports(days: int = 60) -> list:
    """PC ごとの最新と、その前の値(新しい順)"""
    import json
    try:
        lines = REPORTS.read_text(encoding="utf-8").splitlines()[-2000:]
    except OSError:
        return []
    since = (datetime.now().timestamp() - days * 86400)
    rows = []
    for ln in lines:
        try:
            r = json.loads(ln)
            if datetime.fromisoformat(r["at"]).timestamp() >= since:
                rows.append(r)
        except (ValueError, KeyError):
            continue
    rows.sort(key=lambda r: r["at"], reverse=True)
    return rows
