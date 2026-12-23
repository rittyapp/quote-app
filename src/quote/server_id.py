"""このサーバーの番号(16進4桁。例 A3F2)。2026-12-23 ユーザー指示

別々のサーバーの【2】【3】【4】【7】をまとめて1つにしても、違う図面が上書きで混ざらないように、取り込んだ図面と作った Excel の名前の末尾に付ける。
Windows が PC ごとに持つ番号と PC 名から計算するので、ファイルには残さない(【6】DATA ごとコピーしても、別の PC では別の番号になる)。元の番号には戻せない。"""
from __future__ import annotations

import functools
import hashlib
import re
import socket
import sys
import uuid


def _machine() -> str:
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
                return str(winreg.QueryValueEx(k, "MachineGuid")[0])
        except OSError:
            pass
    return f"{uuid.getnode():x}"


@functools.lru_cache(maxsize=1)
def sid() -> str:
    return hashlib.sha256(f"auto-quote-server|{_machine()}|{socket.gethostname().lower()}".encode("utf-8")).hexdigest()[:4].upper()


def tag(name: str) -> str:
    """名前の末尾に番号を付ける(もう付いていれば、そのまま)"""
    return name if re.search(rf"_{sid()}(_\d+)?$", name) else f"{name}_{sid()}"
