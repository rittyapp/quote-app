"""動いている見積アプリ(サーバー)の場所と状態を 【6】DATA/server.json に残す。

ユーザー指示 2026-10-22: 「見積アプリ起動.bat が Python 等の不足で起動できない PC は、ほかの起動しているサーバーに自動でつなぐ」
  - 起動したアプリ: PC名・LANのアドレス・ポート・状態を書き、config/server.yaml の heartbeat_sec ごとに更新。終了時は status: stopped
  - 起動できなかった PC: bat → tools/connect_server.ps1 が server.json を読み、/api/ping が返るサーバーをブラウザで開く
  - フォルダ(NAS)を共有しているので、どの PC からも同じ server.json が見える。PC ごとに1件(servers[PC名])
形:
  {"updated_at": "...", "servers": {"PC名": {"host": "PC名", "ips": ["192.168.1.20"], "port": 8765,
     "urls": ["http://192.168.1.20:8765", "http://PC名:8765"], "lan": true, "status": "running",
     "started_at": "...", "heartbeat_at": "...", "pid": 1234, "data": "M:\\自動見積もり作成\\【6】DATA", "python": "3.9.13"}}}
"""
from __future__ import annotations

import atexit
import json
import os
import socket
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

import yaml

from .paths import CONFIG, DATA

INFO = DATA / "server.json"
CFG = CONFIG / "server.yaml"
_LOCK = threading.Lock()


def config() -> dict:
    c = yaml.safe_load(CFG.read_text(encoding="utf-8")) if CFG.exists() else {}
    return {"share_on_lan": True, "port": 8765, "heartbeat_sec": 30, "stale_sec": 120, **(c or {})}


def lan_ips() -> list[str]:
    """この PC の LAN のアドレス(外に通信はしない。経路の決定だけ)。"""
    ips: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            ips.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return [ip for ip in ips if not ip.startswith("127.")]


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def read(path: Path = INFO) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {"servers": {}}


def _write(update: dict, path: Path = INFO) -> None:
    with _LOCK:
        d = read(path)
        d.setdefault("servers", {})
        d["servers"].update(update)
        d["updated_at"] = _now()
        tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
            for i in range(5):                   # NAS: 他のPCが読んでいる瞬間は置き換えが「アクセス拒否」になる → 少し待って再試行
                try:
                    os.replace(tmp, path)
                    break
                except PermissionError:
                    if i == 4:
                        path.write_text(tmp.read_text(encoding="utf-8"), encoding="utf-8")   # 最後は上書きで書く
                        tmp.unlink()
                        break
                    time.sleep(0.3 * (i + 1))
        except OSError as ex:                    # NAS が一時的に書けない時も、アプリ自体は止めない
            print(f"server.json を書けませんでした: {ex}")
            try:
                tmp.unlink()
            except OSError:
                pass


def entry(port: int, lan: bool, started_at: str, status: str = "running") -> dict:
    host = socket.gethostname()
    ips = lan_ips() if lan else []
    urls = [f"http://{ip}:{port}" for ip in ips] + ([f"http://{host}:{port}"] if lan else []) + [f"http://localhost:{port}"]
    return {"host": host, "ips": ips, "port": port, "urls": urls, "lan": lan, "status": status,
            "started_at": started_at, "heartbeat_at": _now(), "pid": os.getpid(), "data": str(DATA),
            "python": sys.version.split()[0]}


def start(port: int, lan: bool, path: Path = INFO) -> None:
    """起動を記録し、裏で定期的に更新する。終了時は stopped にする。"""
    started = _now()
    host = socket.gethostname()
    _write({host: entry(port, lan, started)}, path)
    sec = max(5, int(config().get("heartbeat_sec") or 30))
    stop = threading.Event()

    def beat():
        while not stop.wait(sec):
            _write({host: entry(port, lan, started)}, path)
    threading.Thread(target=beat, daemon=True).start()

    def bye():
        stop.set()
        _write({host: {**entry(port, lan, started, status="stopped")}}, path)
    atexit.register(bye)


def alive(now: Optional[datetime] = None, path: Path = INFO) -> list[dict]:
    """止まっていない(更新が新しい)サーバー。新しい順。"""
    stale = int(config().get("stale_sec") or 120)
    now = now or datetime.now()
    out = []
    for s in read(path).get("servers", {}).values():
        try:
            age = (now - datetime.fromisoformat(s["heartbeat_at"])).total_seconds()
        except (KeyError, ValueError):
            continue
        if s.get("status") == "running" and age <= stale:
            out.append({**s, "age_sec": int(age)})
    return sorted(out, key=lambda s: s["heartbeat_at"], reverse=True)
