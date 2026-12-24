r"""常駐(タスクトレイ)で動かす(2026-11-16。exe はやめて Python だけで常駐。ユーザー指示「無理せずに常駐させるのでいい」)

`見積アプリ常駐.bat` → `python app.py --tray` で起動すると:
- ターミナルは隠す(中身は常駐モニター /monitor のログで見る。2026-11-16「ターミナルを表示する」はメニューから外した)
- ターミナルの × は効かないようにする(うっかり閉じて止まらないように)。終了はトレイのアイコンを右クリック →「終了」だけ
- ターミナルの「簡易編集モード」を切る(窓の中をクリックすると文字選択になって、見積アプリが固まるのを防ぐ)
- ターミナルの文字は 【6】DATA/logs/console/日付.log にも残す(7日分)。ブラウザの「常駐モニター」(/monitor)で見られる
- 落ちた時は見張り役(guard.py)が起動し直す(2026-12-24 ユーザー指示。2026-11-16 の「しない」から変更)
タスクトレイのアイコンは pystray(pip install pystray pillow)。無い時はターミナルを隠さず、今までどおり動く。
"""
from __future__ import annotations

import collections
import os
import subprocess
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LOG_DIR = ROOT / "logs" / "console"
ICON = ROOT / "tools" / "tray" / "app.ico"
STARTUP_NAME = "見積アプリ常駐(自動起動).bat"
WIN = sys.platform == "win32"

_BUF: "collections.deque[tuple[int, str]]" = collections.deque(maxlen=6000)
_SEQ = [0]
_LK = threading.Lock()
STATE = {"tray": False, "shown": False, "started_at": datetime.now().isoformat(timespec="seconds"), "icon": None}


# ───────── ターミナルの文字を残す ─────────
class _Tee:
    """print した文字を、ターミナル・日ごとのファイル・常駐モニター用の入れ物の3か所に"""

    def __init__(self, orig):
        self.orig = orig
        self.part = ""
        self.encoding = getattr(orig, "encoding", "utf-8") or "utf-8"

    def write(self, s):
        try:
            if self.orig is not None:
                self.orig.write(s)
        except Exception:  # noqa: BLE001
            pass
        with _LK:
            self.part += s
            if "\n" not in self.part:
                return len(s)
            *lines, self.part = self.part.split("\n")
        for ln in lines:
            add_line(ln.rstrip("\r"))
        return len(s)

    def flush(self):
        try:
            if self.orig is not None:
                self.orig.flush()
        except Exception:  # noqa: BLE001
            pass

    def isatty(self):
        return False

    def __getattr__(self, k):
        return getattr(self.orig, k)


def add_line(ln: str) -> None:
    if not ln.strip():
        return
    if not ln.startswith("["):
        ln = f"[{datetime.now():%m/%d %H:%M:%S}] {ln}"
    with _LK:
        _SEQ[0] += 1
        _BUF.append((_SEQ[0], ln))
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_DIR / f"{datetime.now():%Y-%m-%d}.log", "a", encoding="utf-8") as f:
            f.write(ln + "\n")
    except OSError:
        pass


def tee_output() -> None:
    """stdout / stderr を残すようにする(--tray でなくても使える。1回だけ)"""
    if isinstance(sys.stdout, _Tee):
        return
    sys.stdout = _Tee(sys.stdout)
    sys.stderr = _Tee(sys.stderr)


def lines_after(seq: int) -> dict:
    with _LK:
        rows = [r for r in _BUF if r[0] > seq]
        last = _SEQ[0]
    return {"lines": rows[-3000:], "last": last}


def log_days() -> list:
    if not LOG_DIR.exists():
        return []
    return sorted((p.stem for p in LOG_DIR.glob("????-??-??.log")), reverse=True)


def read_day(day: str) -> list:
    p = LOG_DIR / f"{day}.log"
    if not (len(day) == 10 and p.exists()):
        return []
    try:
        return p.read_text(encoding="utf-8", errors="replace").splitlines()[-20000:]
    except OSError:
        return []


def prune(keep_days: int = 7) -> None:
    """7日より古いターミナルのログを消す(access_log.prune から1日1回)"""
    today = datetime.now().date()
    for p in LOG_DIR.glob("????-??-??.log") if LOG_DIR.exists() else []:
        try:
            if (today - datetime.strptime(p.stem, "%Y-%m-%d").date()).days >= keep_days:
                p.unlink()
        except (ValueError, OSError):
            pass


# ───────── ターミナル(Windows のコンソール) ─────────
def _k32():
    import ctypes
    return ctypes.windll.kernel32, ctypes.windll.user32


def console_setup() -> None:
    """簡易編集モードを切る・× を効かなくする・題名"""
    if not WIN:
        return
    try:
        import ctypes
        k, u = _k32()
        h = k.GetStdHandle(-10)                       # 入力
        mode = ctypes.c_uint()
        if k.GetConsoleMode(h, ctypes.byref(mode)):
            k.SetConsoleMode(h, (mode.value & ~0x0040) | 0x0080)     # QUICK_EDIT を外す(EXTENDED_FLAGS が要る)
        hwnd = k.GetConsoleWindow()
        if hwnd:
            u.DeleteMenu(u.GetSystemMenu(hwnd, False), 0xF060, 0)    # SC_CLOSE(× ボタン)を消す
            u.DrawMenuBar(hwnd)
        k.SetConsoleTitleW("見積アプリ(常駐中) — 終了はタスクトレイのアイコンを右クリック →「終了」")
    except Exception as ex:  # noqa: BLE001
        print(f"ターミナルの設定ができませんでした: {ex}")


def show_console(show: bool) -> None:
    if not WIN:
        return
    try:
        k, u = _k32()
        hwnd = k.GetConsoleWindow()
        if hwnd:
            u.ShowWindow(hwnd, 5 if show else 0)
            if show:
                u.SetForegroundWindow(hwnd)
        STATE["shown"] = show
    except Exception:  # noqa: BLE001
        pass


def message(text: str, ok_cancel: bool = False) -> bool:
    """確認の窓は出さない(2026-11-26 ユーザー指示: 窓が行方不明になる。常駐モニターのログに出れば十分)。
    ログ(常駐モニター)に1行で出して、確認は「OK」扱い"""
    t = " ".join(str(text).replace("よろしいですか?", "").split())
    print(f"トレイのメニュー: {t}")
    return True


# ───────── Windows 起動時に自動で起動(スタートアップに bat を置く) ─────────
def _startup_path() -> Path:
    return Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / STARTUP_NAME


def autostart_on() -> bool:
    return WIN and _startup_path().exists()


def refresh_autostart() -> None:
    """自動起動がオンなのに、前の場所(フォルダごと動かす前・NAS へ移す前)の bat を指していたら、今の場所に書き直す(2026-12-19)"""
    try:
        if autostart_on() and str(ROOT / "見積アプリ常駐.bat") not in _startup_path().read_bytes().decode("cp932", "replace"):
            set_autostart(True)
            print(f"自動起動の設定を今の場所に直しました: {ROOT}")
    except Exception as ex:  # noqa: BLE001
        print(f"自動起動の設定を直せませんでした(設定・権限を確認): {ex}")


def set_autostart(on: bool) -> None:
    p = _startup_path()
    if not on:
        if p.exists():
            p.unlink()          # 自分で作った起動用の bat だけを消す(ユーザーの切り替え操作)
        return
    bat = ROOT / "見積アプリ常駐.bat"
    body = ("@echo off\r\n"
            "rem 見積アプリをタスクトレイで起動(見積アプリの「Windows起動時に自動で起動」で作った物。トレイのメニューで外せる)\r\n"
            "rem サインイン直後は NAS がまだつながっていない事があるので、最大3分待つ\r\n"
            "for /l %%i in (1,1,36) do (\r\n"
            f"  if exist \"{bat}\" goto GO\r\n"
            "  timeout /t 5 /nobreak >nul\r\n"
            ")\r\n"
            ":GO\r\n"
            f"call \"{bat}\"\r\n")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(body.encode("cp932", errors="replace"))


def relaunch(open_app: bool = False) -> None:
    """見積アプリ常駐.bat で起動し直す(トレイの「再起動」と、更新の後。2026-12-19 関数に分けた)。
    open_app=False(更新・常駐モニターからの再起動)は、起動後に見積アプリの画面を開かない(2026-12-24 ユーザー指示)"""
    bat = ROOT / "見積アプリ常駐.bat"
    if not bat.exists():
        message(f"再起動用の {bat.name} が見つからないので、再起動できません。終了してから起動し直してください")
        return
    try:
        # 今のアプリが止まってポートが空くのを待ってから、いつもの bat で起動し直す。
        # 終了は「自分と子の処理をまとめて止める(taskkill /T)」なので、直接の子にすると一緒に止められてしまう(2026-11-20 再起動しなかった原因)。
        # → いったん cmd に start で別の処理として出させ、その cmd はすぐ終わらせる(孫は親が居なくなるので巻き込まれない)
        import subprocess
        inner = f'ping -n 8 127.0.0.1 >nul & call "{bat}"'
        p = subprocess.Popen(f'cmd /d /c start "見積アプリ再起動" /min cmd /d /c "{inner}"', cwd=os.environ.get("USERPROFILE") or None,
                             env=dict(os.environ) if open_app else {**os.environ, NO_OPEN: "1"}, creationflags=0x08000000, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        p.wait(timeout=15)                      # 間の cmd が終わってから止める
    except Exception as ex:  # noqa: BLE001
        message(f"再起動の準備ができませんでした: {ex}\n終了してから起動し直してください")
        return
    print("タスクトレイから再起動します(解析AIが作業中ならそのまま続けます)")
    STATE["restart"] = True                    # 解析AI(OpenCode)は止めない(2026-11-20 ユーザー指示)
    quit_now()


NO_OPEN = "QUOTE_NO_OPEN"


def quiet_start() -> bool:
    """更新などで起動し直した時か(画面を開かない)。印は1回で消す(次に人が再起動した時へ引き継がない)"""
    return os.environ.pop(NO_OPEN, "") == "1"


def notify(title: str, text: str) -> None:
    """トレイの通知(Windows の右下に出る)。トレイが無い時は何もしない"""
    icon = STATE.get("icon")
    try:
        if icon is not None:
            icon.notify(text, title)
            icon.update_menu()
    except Exception:  # noqa: BLE001
        pass


# ───────── タスクトレイ ─────────
def _image():
    from PIL import Image, ImageDraw
    try:
        im = Image.open(ICON)
        im.size  # noqa: B018
        return im.convert("RGBA")
    except Exception:  # noqa: BLE001
        im = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        ImageDraw.Draw(im).rounded_rectangle([0, 0, 63, 63], radius=12, fill=(70, 130, 245, 255))
        return im


def start_tray(url: str, on_exit) -> bool:
    """トレイにアイコンを出す。出せたら True(出せなければターミナルを隠さない)"""
    try:
        import pystray
        from pystray import Menu, MenuItem as Item
    except Exception:  # noqa: BLE001
        print("[!] タスクトレイのアイコンを出せません(pystray が入っていません)。ターミナルのまま動きます。"
              "  入れるには: python -m pip install pystray pillow")
        return False

    def open_app(icon=None, item=None):
        import webbrowser
        webbrowser.open(url)

    def open_monitor(icon=None, item=None):
        import webbrowser
        webbrowser.open(url + "/monitor")

    def toggle_console(icon, item):
        show_console(not STATE["shown"])

    def open_logs(icon, item):
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        os.startfile(str(LOG_DIR)) if WIN else None

    def toggle_auto(icon, item):
        try:
            set_autostart(not autostart_on())
        except Exception as ex:  # noqa: BLE001
            threading.Thread(target=message, args=(f"自動起動の設定を変えられませんでした: {ex}",), daemon=True).start()

    def quit_app(icon, item):
        # 確認の窓はトレイのメニューの処理の中で出さない(2026-11-16: そこで出すと OK もキャンセルも押せなくなった)。
        # 別の処理(スレッド)で出す
        if STATE.get("asking"):
            return
        STATE["asking"] = True
        threading.Thread(target=_ask_quit, args=(icon,), daemon=True).start()

    def open_accounts(icon=None, item=None):      # 解析AIのアカウント設定(ログイン・APIキーの状態。2026-12-09)
        import webbrowser
        webbrowser.open(url + "/accounts")

    def claude_run(level, which="claude"):
        # 「Claudeで解析する」(2026-11-16 ユーザー指示)。常駐モニターはどのPCからも開けるので、頼めるのはここ(サーバーのPC)だけ
        def go(icon, item):
            if STATE.get("asking_ai"):
                return
            STATE["asking_ai"] = True
            threading.Thread(target=_claude_go, args=(level, which), daemon=True).start()
        return go

    def _claude_go(level, which="claude"):
        try:
            from . import agent_runner as ar, store
            gem = which == "gemini"
            label = "Gemini" if gem else "Claude"
            name = "Gemini(agy)" if gem else ("Sonnet 低(考える深さ 低・速い)" if level == "low" else "Sonnet 中(考える深さ 中)")
            print(f"トレイのメニュー: {label} で解析する が押されました")
            if not ar.find_claude(None, which):
                r = ar.use_claude(level, "トレイのメニュー", which)          # ログに「代わりはできませんでした」を残す
                message(r["message"])
                return
            if ar.status(lite=True).get("running"):
                message("今、解析AIが動いています。終わってから(または止めてから)にしてください")
                return
            n = len(store.todo_pages())
            if not n:
                message("読み取り待ちのページがありません")
                return
            if not message(f"読み取り待ち {n} ページを {'' if gem else 'Claude '}{name} で解析します。\n{'Gemini の有料APIキーを使います。' if gem else 'Claude のトークンを使います。'}よろしいですか?", ok_cancel=True):
                return
            STATE["asking_ai"] = False             # 再起動・終了は別の印なので、ここで待たせても止まらない(2026-11-26)
            r = ar.use_claude(level, "トレイのメニュー", which)
            if not r.get("ok"):
                message(r.get("message") or "始められませんでした")
        except Exception as ex:  # noqa: BLE001
            print(f"{which} で解析を始められませんでした: {type(ex).__name__}: {ex}")
            message(f"{which} で解析を始められませんでした: {ex}")
        finally:
            STATE["asking_ai"] = False

    def _ask_quit(icon):
        try:
            ok = message("見積アプリを終了します。\nほかのPCからも使えなくなります。よろしいですか?", ok_cancel=True)
        finally:
            STATE["asking"] = False
        if not ok:
            return
        print("タスクトレイから終了しました")
        quit_now()

    def restart_app(icon, item):
        # 再起動(2026-11-19 ユーザー指示)。確認の窓は別の処理で出す(終了と同じ理由)
        if STATE.get("asking"):
            return
        STATE["asking"] = True
        threading.Thread(target=_ask_restart, args=(icon,), daemon=True).start()

    def _ask_restart(icon):
        try:
            ok = message("見積アプリを再起動します(数秒〜十数秒止まります)。\n解析AIが作業中ならそのまま続けます(起動し直したアプリが見守ります)。よろしいですか?", ok_cancel=True)
        finally:
            STATE["asking"] = False
        if not ok:
            return
        relaunch(open_app=True)              # この PC の人が押した再起動は、普段の起動と同じ

    # 解析AI: 普段は OpenCode。Claude・Gemini はここから押した時だけ(自動では使わない。上限・枠切れで OpenCode に戻る。2026-12-09 ユーザー指示)
    _claude_item = Item("Claudeで解析する(Sonnet・トークンを使います)", Menu(
        Item("Sonnet 低(考える深さ 低・速い)", claude_run("low", "claude")),
        Item("Sonnet 中(考える深さ 中)", claude_run("medium", "claude"))))
    _gemini_item = Item("Geminiで解析する(agy・有料APIキーを使います)", claude_run("low", "gemini"))
    def update_app(icon, item):
        # GitHub の新しい版に更新(2026-12-19 ユーザー指示: 通知が出てクリックしたら簡単に更新)。押した = 更新する(確認の窓は出さない)
        def go():
            from . import updater
            r = updater.apply()                     # うまくいけば updater が起動し直す
            if not r.get("ok"):
                message(r.get("message") or "更新できませんでした")
        threading.Thread(target=go, daemon=True).start()

    def _upd_label(item):
        from . import updater
        return f"★ 更新する(配布元に新しい版 {updater.brief().get('behind') or 0}件)"

    def _upd_visible(item):
        from . import updater
        return bool(updater.brief().get("behind"))

    menu = Menu(
        Item(_upd_label, update_app, visible=_upd_visible),
        Item("見積アプリを開く", open_app, default=True),   # アイコンのクリックで見積アプリの画面(2026-12-20 ユーザー指示)
        Item("常駐モニター(ログ・接続PC・操作・アカウント・更新)", open_monitor),   # 右クリックのメニューから
        # 2026-12-19 ユーザー指示: ログのフォルダ・Claude/Gemini で解析・アカウント設定は常駐モニター(ログ / 操作 / アカウント・更新)へ移した
        Menu.SEPARATOR,
        Item("Windows起動時に自動で起動", toggle_auto, checked=lambda i: autostart_on()),
        Menu.SEPARATOR,
        Item("再起動(見積アプリを起動し直す)", restart_app),
        Item("終了(見積アプリを止める)", quit_app),
    )
    try:
        icon = pystray.Icon("mitsumori", _image(), "見積アプリ(" + url.replace("http://", "") + ")", menu)
        icon.run_detached()
    except Exception as ex:  # noqa: BLE001
        print(f"[!] タスクトレイのアイコンを出せませんでした: {type(ex).__name__}: {ex}。ターミナルのまま動きます")
        return False
    STATE.update(tray=True, icon=icon, on_exit=on_exit)
    return True


def quit_now() -> None:
    """アイコンを消して見積アプリを止める(トレイの「終了」・常駐モニターの「終了」)"""
    icon = STATE.get("icon")
    try:
        if icon is not None:
            icon.visible = False            # 先にアイコンを消す(残像が残らないように)
    except Exception:  # noqa: BLE001
        pass
    try:                                    # 見張り役に「予定どおりの終了」と知らせる
        from . import guard
        guard.expect("restart" if STATE.get("restart") else "quit")
    except Exception:  # noqa: BLE001
        pass
    fn = STATE.get("on_exit") or kill_self_tree
    fn()


def kill_self_tree() -> None:
    """自分と、自分が起動した解析AI(OpenCode 等)をまとめて止める(ターミナルを閉じた時と同じ)"""
    if WIN:
        try:
            subprocess.run(["taskkill", "/PID", str(os.getpid()), "/T", "/F"], capture_output=True, creationflags=0x08000000, timeout=20)
        except Exception:  # noqa: BLE001
            pass
    os._exit(0)
