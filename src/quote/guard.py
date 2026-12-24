"""見積アプリの見張り役(2026-12-24 ユーザー指示: 人が終了した時以外は、落ちたら自動で起動し直す)

- 常駐で起動したアプリが、見張り役を別のプログラム(python -I guard.py)として1つ出す。アプリが止まると:
    人の「終了」                 → 何もしない
    更新・再起動                 → 新しいアプリが立ち上がるまで見届ける(新しい版が壊れていて立ち上がらない時も分かる)
    それ以外(落ちた・固まった)  → 見積アプリ常駐.bat で起動し直す。画面は開かない
- 10分もたずに続けて落ちて、5回起動し直してもだめなら、もうやめて、このサーバーの画面いっぱいに警告のページを開く
- 理由(終了の番号・落ちた場所)は logs/crash_日時.txt とターミナルのログに残す
見張り役として動く時は、標準の部品だけを使う(アプリの側が壊れていても動くように)。
"""
from __future__ import annotations

import html
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

WIN = sys.platform == "win32"
MAX_RETRY = 5
STABLE_SEC = 600                 # これだけ動いてから落ちた物は「続けて」と数えない
BEAT_SEC, HANG_MISS = 30, 10     # 30秒ごとに返事を確かめ、続けて10回(約5〜7分)返事が無ければ固まったとみなす
UP_SEC = 150                     # 起動し直してから、返事が来るまで待つ時間
RETRY_ENV, QUIET_ENV = "QUOTE_GUARD_RETRY", "QUOTE_NO_OPEN"
CODES = {0xC0000005: "部品の強制終了(メモリの読み書き違反)", 0xC0000006: "フォルダ(NAS・ディスク)との通信切れ", 0xC00000FD: "処理の重なりすぎ(スタックあふれ)",
         0xC0000409: "部品の強制終了", 0xC0000374: "部品の強制終了(メモリの破損)", 0xC000013A: "窓が閉じられた", 0xC0000017: "メモリ不足", 1: "強制終了、または起動の途中の失敗"}


# ---------------------------------------------------------------- 控え(このPCのディスク)
def _load(d: Path) -> dict:
    try:
        v = json.loads((d / "guard.json").read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(d: Path, **kv) -> None:
    v = {**_load(d), **kv}
    try:
        d.mkdir(parents=True, exist_ok=True)
        t = d / f"guard.{os.getpid()}.tmp"
        t.write_text(json.dumps(v, ensure_ascii=False, indent=1), encoding="utf-8")
        t.replace(d / "guard.json")
    except OSError:
        pass


# ---------------------------------------------------------------- 見張り役
class _Proc:
    """アプリのプログラム(番号で見る)"""

    def __init__(self, pid: int):
        self.pid, self.h = pid, None
        if WIN:
            import ctypes
            from ctypes import wintypes
            self.k = ctypes.WinDLL("kernel32", use_last_error=True)
            self.k.OpenProcess.restype = wintypes.HANDLE
            self.k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            self.k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            self.k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            self.h = self.k.OpenProcess(0x00100000 | 0x1000, False, pid)            # SYNCHRONIZE | QUERY_LIMITED_INFORMATION

    def wait(self, sec: float) -> bool:
        """sec 秒まで待つ。止まっていれば True"""
        if WIN:
            return not self.h or self.k.WaitForSingleObject(self.h, int(sec * 1000)) == 0
        end = time.time() + sec
        while True:
            try:
                if Path(f"/proc/{self.pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z":
                    return True
            except OSError:
                return True
            if time.time() >= end:
                return False
            time.sleep(0.1)

    def code(self):
        if WIN and self.h:
            import ctypes
            from ctypes import wintypes
            c = wintypes.DWORD()
            if self.k.GetExitCodeProcess(self.h, ctypes.byref(c)):
                return c.value
        return None

    def kill(self) -> None:
        """アプリだけ止める(解析AIはそのまま。起動し直したアプリが見守る)"""
        if WIN:
            subprocess.run(["taskkill", "/PID", str(self.pid), "/F"], capture_output=True, creationflags=0x08000000, timeout=30)
        else:
            os.kill(self.pid, 9)
        self.wait(20)


def ping(port: int, root: str, timeout: float = 10):
    """そのフォルダの見積アプリが返事をすれば、そのプログラムの番号"""
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for p in range(port, port + 5):
        try:
            with socket.create_connection(("127.0.0.1", p), timeout=1):
                pass
            with op.open(f"http://127.0.0.1:{p}/api/ping", timeout=timeout) as r:
                v = json.loads(r.read().decode("utf-8"))
            if v.get("data") == root:
                return v.get("pid") or True
        except (OSError, ValueError):
            continue
    return None


class Guard:
    def __init__(self, pid: int, port: int, root: str, state: str):
        self.pid, self.port, self.root, self.d = pid, port, root, Path(state)
        self.bat = Path(root) / "見積アプリ常駐.bat"
        self.logs = Path(root) / "logs"

    def log(self, text: str) -> None:
        ln = f"[{datetime.now():%m/%d %H:%M:%S}] {text}\n"
        for p in (self.d / "guard.log", self.logs / "console" / f"{datetime.now():%Y-%m-%d}.log"):
            try:
                p.parent.mkdir(parents=True, exist_ok=True)
                with open(p, "a", encoding="utf-8") as f:
                    f.write(ln)
            except OSError:
                pass

    def leaving(self) -> bool:
        """Windows の終了・サインアウトの途中"""
        if not WIN:
            return False
        import ctypes
        return bool(ctypes.windll.user32.GetSystemMetrics(0x2000))

    def watch(self) -> tuple:
        """アプリが止まるまで見る → (動いていた秒数, 理由)"""
        t0, miss, last = time.time(), 0, time.time()
        p = _Proc(self.pid)
        while not p.wait(BEAT_SEC):
            now = time.time()
            if now - last > BEAT_SEC * 4:                                   # PC が眠っていた後は数え直し
                miss = 0
            miss = 0 if ping(self.port, self.root) else miss + 1
            last = time.time()
            if miss >= HANG_MISS:
                p.kill()
                return time.time() - t0, "固まって返事をしなくなった"
        c = p.code()
        return time.time() - t0, "突然止まった" + (f"({CODES.get(c, '理由は不明')}・番号 {c if c < 65536 else hex(c)})" if c is not None else "")

    def keep(self, why: str, up: float) -> dict:
        """落ちた時の記録"""
        tr = ""
        try:
            tr = (self.d / "crash.txt").read_text(encoding="utf-8", errors="replace").strip()[-20000:]
            (self.d / "crash.txt").unlink()
        except OSError:
            pass
        last = []
        try:
            last = (self.logs / "console" / f"{datetime.now():%Y-%m-%d}.log").read_text(encoding="utf-8", errors="replace").splitlines()[-25:]
        except OSError:
            pass
        r = {"at": datetime.now().isoformat(timespec="seconds"), "why": why, "up_min": round(up / 60, 1), "last": last[-12:]}
        body = f"止まった時刻: {r['at']}\n理由: {why}\n動いていた時間: {r['up_min']}分\n\n--- 落ちた場所 ---\n{tr or '(記録なし)'}\n\n--- 直前のログ ---\n" + "\n".join(last) + "\n"
        for base in (self.logs, self.d):
            try:
                base.mkdir(parents=True, exist_ok=True)
                (base / f"crash_{datetime.now():%Y%m%d_%H%M%S}.txt").write_text(body, encoding="utf-8")
                break
            except OSError:
                continue
        return r

    def launch(self) -> None:
        env = {**os.environ, QUIET_ENV: "1", RETRY_ENV: "1"}
        kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "env": env, "cwd": os.environ.get("USERPROFILE") or None}
        if WIN:
            subprocess.Popen(f'cmd /d /c start "見積アプリ再起動" /min cmd /d /c "call "{self.bat}""', creationflags=0x08000000, **kw)
        else:
            subprocess.Popen(["sh", str(self.bat)], start_new_session=True, **kw)

    def wait_up(self, sec: float) -> bool:
        end = time.time() + sec
        while time.time() < end:
            p = ping(self.port, self.root)
            if p and p != self.pid:
                return True
            time.sleep(2)
        return False

    def run(self) -> str:
        up, why = self.watch()
        ex = _load(self.d).get("expect") or {}
        kind = ex.get("kind") if ex.get("pid") == self.pid else None
        if kind == "quit" or self.leaving():
            return "quit"
        if kind == "restart":
            if self.wait_up(UP_SEC):
                return "restarted"
            why = "更新・再起動の後、立ち上がらなかった"
        else:
            time.sleep(3)
            if self.leaving():
                return "quit"
        fails = [] if up >= STABLE_SEC else list(_load(self.d).get("fails") or [])
        fails.append(self.keep(why, up))
        while True:
            _save(self.d, fails=fails)
            n = len(fails)
            if n > MAX_RETRY:
                self.log(f"[!] 見積アプリが止まっています。{MAX_RETRY}回起動し直しましたが動かないので、自動の起動をやめました(人の対応が必要): {fails[-1]['why']}")
                self.alert(fails)
                return "gave up"
            if ping(self.port, self.root):                                  # 人が先に起動していた
                return "up"
            for _ in range(180):                                            # NAS が切れている時は、つながるまで待つ(最大15分)
                if self.bat.exists():
                    break
                time.sleep(5)
            self.log(f"見積アプリが落ちたので({fails[-1]['why']})、自動で起動し直します({n}回目)")
            time.sleep(min(5 * (n - 1), 20))
            self.launch()
            if self.wait_up(UP_SEC):
                return "relaunched"                                         # この後は、新しいアプリが出した見張り役が見る
            fails.append(self.keep("起動し直したが、立ち上がらなかった", 0))

    def alert(self, fails: list) -> None:
        """サーバーPCの画面いっぱいの警告"""
        e = html.escape
        rows = "".join(f"<tr><td>{e(str(x.get('at', '')).replace('T', ' '))}</td><td>{e(str(x.get('why', '')))}</td></tr>" for x in fails[-6:])
        last = e("\n".join(fails[-1].get("last") or []) or "(記録なし)")
        page = f"""<!DOCTYPE html><html lang="ja"><head><meta charset="utf-8"><title>【重大】見積アプリが止まっています</title><style>
html,body{{margin:0;min-height:100%;background:#b00020;color:#fff;font-family:"BIZ UDPGothic","Yu Gothic UI","Meiryo",sans-serif}}
main{{min-height:100vh;box-sizing:border-box;padding:4vh 5vw;border:18px solid #ffd400;display:flex;flex-direction:column;gap:2.4vh}}
h1{{font-size:clamp(34px,6vw,92px);margin:0;line-height:1.2}} .l{{font-size:clamp(18px,2vw,30px);line-height:1.6;margin:0}}
.do{{background:#fff;color:#1a1a1a;border-radius:12px;padding:2vh 2.5vw;font-size:clamp(17px,1.6vw,25px);line-height:1.8}} .do b{{color:#b00020}} ol{{margin:.4em 0 0;padding-left:1.5em}}
table{{border-collapse:collapse;font-size:17px}} td{{border:1px solid #ffffff80;padding:5px 14px}} pre{{background:#00000055;padding:12px;font:14px/1.5 "BIZ UDGothic","MS Gothic",monospace;white-space:pre-wrap;word-break:break-all;margin:6px 0 0}} code{{word-break:break-all}} summary{{cursor:pointer;font-size:17px}}
</style></head><body><main><h1>⚠ 見積アプリが止まっています</h1>
<p class="l">{MAX_RETRY}回自動で起動し直しましたが、動きませんでした。自動の起動はやめています。<br><b>いま、だれも見積アプリを使えません。</b></p>
<div class="do"><b>してほしい事</b><ol><li>このサーバーPC({e(socket.gethostname())})を再起動する。急ぐ時は <code>{e(str(self.bat))}</code> をダブルクリックする。</li>
<li>それでもこの画面がまた出る時は、この画面の写真と、下のフォルダの <code>crash_</code> で始まる一番新しいファイルを、アプリを直す人に送る。<br><code>{e(str(self.logs))}</code></li></ol></div>
<table><tr><td>止まった時刻</td><td>理由</td></tr>{rows}</table><details><summary>直前のログを見る</summary><pre>{last}</pre></details></main></body></html>"""
        f = self.d / "見積アプリ停止の警告.html"
        try:
            f.write_text(page, encoding="utf-8")
            if WIN:
                import ctypes
                ctypes.windll.shell32.ShellExecuteW(None, "open", str(f), None, None, 3)      # 最大化して開く
        except Exception as ex:  # noqa: BLE001
            self.log(f"[!] 警告の画面を開けませんでした: {ex}")


# ---------------------------------------------------------------- アプリの側から呼ぶ
def _dir() -> Path:
    from . import local_cache as lc
    return lc.root() / f"見張り_{lc.base_id()}"


_FH: dict = {}


def begin() -> None:
    """アプリの起動の始め: 落ちた場所を書き残す準備。人が起動した時は、前の失敗を忘れる"""
    retry = os.environ.pop(RETRY_ENV, "") == "1"
    d = _dir()
    if not retry:
        _save(d, fails=[], expect=None)
    else:
        f = (_load(d).get("fails") or [{}])[-1]
        print(f"見積アプリが止まったので、自動で起動し直しました({f.get('at', '')[11:16]} {f.get('why', '')})")
    try:
        import faulthandler
        d.mkdir(parents=True, exist_ok=True)
        _FH["f"] = open(d / "crash.txt", "w", encoding="utf-8")  # noqa: SIM115  止まるまで開いておく
        faulthandler.enable(_FH["f"], all_threads=True)
    except (OSError, ValueError, RuntimeError):
        pass


def start(port: int) -> None:
    """見張り役を1つ出す"""
    from .paths import DATA
    kw = {"creationflags": 0x08000000 | 0x00000200} if WIN else {"start_new_session": True}         # 窓なし・別のグループ
    subprocess.Popen([sys.executable, "-I", str(Path(__file__).resolve()), str(os.getpid()), str(port), str(DATA), str(_dir())],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=str(_dir()), **kw)


def expect(kind: str) -> None:
    """これから止まるのは予定どおり(quit = 人の終了 / restart = 更新・再起動)"""
    _save(_dir(), expect={"pid": os.getpid(), "kind": kind})


if __name__ == "__main__":
    Guard(int(sys.argv[1]), int(sys.argv[2]), sys.argv[3], sys.argv[4]).run()
