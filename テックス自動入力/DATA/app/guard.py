"""実行中の安全装置(2026-10-27 ユーザー指示)

* 実行中は人のマウス操作を受け付けない(自動入力が送るクリックは通す)
* 人がキーボードのどのキーを押しても、すぐに止める(押したキーはTECHSに届けない)

止める仕組みを重ねて持つ(どれか1つが壊れても止まるように):
  1. 低レベルキーボードフック: 人のキー(自動入力が送った物ではない)を検出 → 中断フラグ + マウスの封鎖を即解除
  2. フックの張り直し: Windowsが黙ってフックを外す事があるので、1秒ごとに張り直す
  3. 予備の見張り: フックが動いていなくても、キーの押下状態(GetAsyncKeyState)を見て、
     自動入力が送らないキー(英字・数字・F1〜F12・スペース等)が押されたら中断
  4. 毎キー・毎クリックの前に check() で中断フラグを確認(techs から呼ぶ)
  5. 最後の砦: 中断から5秒たっても本体が止まらない(固まっている)時は、プロセスごと終了
  6. マウス封鎖は最長 max_block_sec で自動解除。プロセスが終われば Windows が必ず解除する
"""
import ctypes
import logging
import os
import sys
import threading
import time

log = logging.getLogger("guard")
IS_WIN = sys.platform == "win32"

_abort = threading.Event()
_reason = {"v": ""}
_state = {"running": False, "block": False, "thread": None, "tid": 0, "poll": None, "until": 0.0, "gen": 0}


def aborted():
    return _abort.is_set()


def reason():
    return _reason["v"]


def trigger(why):
    if not _abort.is_set():
        _reason["v"] = why
        _abort.set()
        _state["block"] = False           # マウスはすぐ返す
        log.warning("中断: %s", why)
        threading.Thread(target=_last_resort, args=(_state["gen"],), daemon=True).start()


def _last_resort(gen):
    time.sleep(5)
    # 同じ回の実行がまだ止まっていない時だけ(「続行」で始め直した次の回は対象外)
    if _state["running"] and _state["gen"] == gen and _abort.is_set():
        log.error("中断後5秒たっても止まらないため、プロセスを終了します")
        logging.shutdown()
        os._exit(1)


if IS_WIN:
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    WH_KEYBOARD_LL, WH_MOUSE_LL = 13, 14
    WM_KEYDOWN, WM_SYSKEYDOWN, WM_TIMER, WM_QUIT = 0x100, 0x104, 0x113, 0x12
    LLKHF_INJECTED, LLMHF_INJECTED = 0x10, 0x01
    LRESULT = ctypes.c_ssize_t
    HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

    class KBD(ctypes.Structure):
        _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class MSLL(ctypes.Structure):
        _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD), ("flags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    user32.SetWindowsHookExW.restype = wintypes.HHOOK
    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
    user32.CallNextHookEx.restype = LRESULT
    user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
    user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE

    def _kb(n, wp, lp):
        try:
            if n == 0 and wp in (WM_KEYDOWN, WM_SYSKEYDOWN):
                k = ctypes.cast(lp, ctypes.POINTER(KBD)).contents
                if not (k.flags & LLKHF_INJECTED):
                    trigger(f"キーボードが押されたため中断しました(キー {k.vkCode})")
                    return 1                       # 押したキーはTECHSに届けない
        except Exception:
            pass
        return user32.CallNextHookEx(None, n, wp, lp)

    def _ms(n, wp, lp):
        try:
            if n == 0 and _state["block"] and time.time() < _state["until"]:
                m = ctypes.cast(lp, ctypes.POINTER(MSLL)).contents
                if not (m.flags & LLMHF_INJECTED):
                    return 1                       # 人のマウス操作は捨てる
        except Exception:
            pass
        return user32.CallNextHookEx(None, n, wp, lp)

    _KB, _MS = HOOKPROC(_kb), HOOKPROC(_ms)

    def _hook_thread(ready):
        _state["tid"] = kernel32.GetCurrentThreadId()
        h = kernel32.GetModuleHandleW(None)
        hooks = [user32.SetWindowsHookExW(WH_KEYBOARD_LL, _KB, h, 0), user32.SetWindowsHookExW(WH_MOUSE_LL, _MS, h, 0)]
        log.info("安全装置: キーボード監視=%s マウス封鎖=%s", bool(hooks[0]), bool(hooks[1]))
        ready.set()
        user32.SetTimer(None, 0, 1000, None)
        msg = wintypes.MSG()
        while _state["running"] and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_TIMER:            # 1秒ごとに張り直す(Windowsが外していても戻る)
                for x in hooks:
                    if x:
                        user32.UnhookWindowsHookEx(x)
                hooks = [user32.SetWindowsHookExW(WH_KEYBOARD_LL, _KB, h, 0),
                         user32.SetWindowsHookExW(WH_MOUSE_LL, _MS, h, 0)]
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        for x in hooks:
            if x:
                user32.UnhookWindowsHookEx(x)

    # 自動入力が送らないキー: A〜Z(Vは Ctrl+V で使う)・0〜9・スペース・F1〜F12・Tab・BackSpace・Delete・Insert・PageUp/Down・矢印左右上
    _POLL_KEYS = [k for k in range(0x41, 0x5B) if k != 0x56] + list(range(0x30, 0x3A)) + \
        [0x20] + list(range(0x70, 0x7C))
    # Tab・矢印・Delete などは見ない: TECHS側が自分で送る事があり、人が押していないのに止まった(2026-10-27 実機 キー9=Tab)。
    # これらのキーは1番目のフック(人のキーだけを見分けられる)で止まる

    def _poll_thread(allow_type):
        keys = [k for k in _POLL_KEYS if not (allow_type and (0x30 <= k <= 0x5A or k == 0x20))]
        for k in keys:
            user32.GetAsyncKeyState(k)             # 前の押下記録を読み捨てる
        while _state["running"] and not _abort.is_set():
            for k in keys:
                if user32.GetAsyncKeyState(k) & 0x8000:
                    trigger(f"キーボードが押されたため中断しました(予備の見張り キー {k})")
                    break
            time.sleep(0.03)


def start(block_mouse=True, max_block_sec=1800, allow_type=False):
    """実行開始時に呼ぶ。allow_type: キー入力方式(type)の列があり英数字を送る時は予備の見張りで英数字を見ない"""
    _state["gen"] += 1
    _abort.clear()
    _reason["v"] = ""
    if not IS_WIN:
        return
    _state.update(running=True, block=bool(block_mouse), until=time.time() + max_block_sec)
    ready = threading.Event()
    t = threading.Thread(target=_hook_thread, args=(ready,), daemon=True)
    t.start()
    ready.wait(2)
    _state["thread"] = t
    p = threading.Thread(target=_poll_thread, args=(allow_type,), daemon=True)
    p.start()
    _state["poll"] = p


def stop():
    """実行終了時に必ず呼ぶ(finally)。マウスを返し、監視を止める"""
    _state["block"] = False
    _state["running"] = False
    if IS_WIN and _state.get("tid"):
        try:
            user32.PostThreadMessageW(_state["tid"], WM_QUIT, 0, 0)
        except Exception:
            pass
    t = _state.get("thread")
    if t:
        t.join(2)
    _state.update(thread=None, tid=0, poll=None)
