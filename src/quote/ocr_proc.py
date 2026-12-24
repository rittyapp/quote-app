"""OCR を別のプログラム(ocr_child.py)に頼む(2026-12-24)。

部品が強制終了しても落ちるのは子のプログラムだけで、見積アプリは動き続ける。
- Crash = この図面を読んでいて落ちた(同じ図面をもう読まない)
- Off   = この PC では OCR の部品そのものが動かない(図面のせいではない)。起動し直すまで頼まない
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

TIMEOUT, IDLE = 600, 300                     # 1件の上限(秒)・使わない時に子を閉じるまで(部品がメモリを使うため)
_LOCK = threading.RLock()
_S: dict = {"p": None, "q": None, "ok": False, "off": None, "timer": None}


class Crash(Exception):
    pass


class Off(Exception):
    pass


def _fault() -> Path:
    from . import local_cache as lc
    try:
        lc.root().mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return lc.root() / "ocr_fault.txt"


def _close() -> None:
    with _LOCK:
        p, _S["p"] = _S["p"], None
        if p:
            try:
                p.kill()
                p.wait(10)
            except (OSError, subprocess.SubprocessError):
                pass


def _open() -> None:
    kw = {"creationflags": 0x08000000 | 0x00004000} if sys.platform == "win32" else {}       # 窓なし・優先度は低め
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "AQ_FAULT": str(_fault())}
    p = subprocess.Popen([sys.executable, str(Path(__file__).with_name("ocr_child.py"))], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, env=env, **kw)
    q: queue.Queue = queue.Queue()

    def rd():
        for ln in p.stdout:
            q.put(ln)
        q.put(None)
    threading.Thread(target=rd, daemon=True).start()
    _S.update(p=p, q=q)


def _ask(msg: dict, timeout: float):
    if _S["p"] is None or _S["p"].poll() is not None:
        _open()
    p = _S["p"]
    try:
        p.stdin.write((json.dumps(msg, ensure_ascii=True) + "\n").encode("ascii"))
        p.stdin.flush()
        ln = _S["q"].get(timeout=timeout)
    except queue.Empty:
        _close()
        raise Crash(f"{int(timeout)}秒たっても終わりませんでした") from None
    except OSError:
        ln = None
    if ln is None:
        try:
            c = p.wait(10)
        except subprocess.TimeoutExpired:
            c = None
        _close()
        raise Crash(f"部品が強制終了しました(番号 {hex(c & 0xFFFFFFFF) if c is not None and abs(c) > 65535 else c})")
    r = json.loads(ln)
    if not r["ok"]:
        raise RuntimeError(r["error"])
    return r["r"]


def _keep_fault(why: str) -> None:
    """落ちた場所を logs/ocr_crash.txt に残す(原因を調べるため)"""
    try:
        from .paths import DATA
        (DATA / "logs").mkdir(exist_ok=True)
        (DATA / "logs" / "ocr_crash.txt").write_text(f"{why}\n\n{_fault().read_text(encoding='utf-8', errors='replace')[-15000:]}", encoding="utf-8")
    except OSError:
        pass


def _ready() -> None:
    """OCR の部品が動くか試す。落ちたら、アプリの側で部品を用意してもう一度。それでもだめなら Off"""
    from . import vc_fix
    try:
        _ask({"op": "check"}, 300)
    except Crash as ex:
        _keep_fault(str(ex))
        why = "この PC では使えません"
        if vc_fix.WIN:
            print("画像の文字を読む部品(OCR)が動かないので、足りない Windows の部品を用意しています…")
            vc_fix.drop()
            why = vc_fix.private()
            if not why:
                try:
                    _ask({"op": "check"}, 300)
                    print("用意した部品で、画像の文字を読む部品(OCR)が動くようになりました")
                    _S.update(ok=True, off=None)
                    return
                except Crash as ex2:
                    _keep_fault(f"部品を用意した後: {ex2}")
                    vc_fix.drop()
                    why = f"用意した部品でも同じでした: {ex2}"
        _S["off"] = why
        print(f"[!] この PC では、画像の図面の文字を読む部品(OCR)が動きません。{why}。見積アプリはそのまま使えます(下読みと寸法の照合だけ休みます)。"
              "直すには、常駐モニター →「起動・更新・入れ方」→「OCR を直す」を押してください")
        raise Off(why) from None
    _S["ok"] = True


def state() -> dict:
    return {"off": _S["off"], "ok": bool(_S["ok"]), "fixing": bool(_S.get("fixing"))}


def fix() -> dict:
    """常駐モニターの「OCR を直す」: Microsoft の正式な部品を入れて、動くか試す"""
    from . import vc_fix
    if _S.get("fixing"):
        return {"ok": False, "message": "いま直しています。サーバーPCの画面に許可の窓が出ていないか見てください"}
    _S["fixing"] = True
    try:
        r = vc_fix.official()
        print(f"OCR を直す: {r['message']}")
        if not r["ok"] or r.get("reboot"):
            return r
        with _LOCK:
            _close()
            _S.update(ok=False, off=None)
            try:
                _ready()
            except Off:
                return {"ok": False, "message": "部品は入りましたが、OCR はまだ動きません。logs フォルダの ocr_crash.txt を、アプリを直す人に送ってください"}
            finally:
                _close()
        print("OCR が動くようになりました")
        return {"ok": True, "message": "OCR が動くようになりました。再起動は要りません"}
    finally:
        _S["fixing"] = False


def call(op: str, timeout: float = TIMEOUT, **kw):
    with _LOCK:
        if _S["off"]:
            raise Off(_S["off"])
        if _S["timer"]:
            _S["timer"].cancel()
        try:
            if not _S["ok"]:                             # 初めの1回: 部品が動く PC か
                _ready()
            return _ask({"op": op, **kw}, timeout)
        finally:
            t = threading.Timer(IDLE, _close)
            t.daemon = True
            t.start()
            _S["timer"] = t
