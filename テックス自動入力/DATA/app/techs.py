"""TECHS-BK 見積入力画面の操作（Windows専用）

安全のため:
  * 「登録(F3)」などのファンクションキーは一切押さない（入力だけ。登録は人が確認して行う）
  * 毎キー入力前に、TECHS画面が最前面か・マウスが画面左上隅にないかを確認し、違えば中断
"""
import sys
import time
import ctypes
import logging

IS_WIN = sys.platform == "win32"
log = logging.getLogger("techs")

if IS_WIN:
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32


class Aborted(Exception):
    """利用者の操作や画面状態の変化で中断"""


def set_dpi_aware():
    """モニターごとのDPIに対応（4Kと2Kを混在させても座標がずれないように Per-Monitor V2 を優先）"""
    if not IS_WIN:
        return
    try:
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):  # PER_MONITOR_AWARE_V2
            return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


if IS_WIN:
    _H = wintypes.HWND
    user32.GetWindowRect.argtypes = [_H, ctypes.POINTER(wintypes.RECT)]
    user32.IsWindow.argtypes = [_H]
    user32.IsWindowVisible.argtypes = [_H]
    user32.IsIconic.argtypes = [_H]
    user32.ShowWindow.argtypes = [_H, ctypes.c_int]
    user32.SetForegroundWindow.argtypes = [_H]
    user32.GetForegroundWindow.restype = _H
    user32.GetWindowTextLengthW.argtypes = [_H]
    user32.GetWindowTextW.argtypes = [_H, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [_H, ctypes.POINTER(wintypes.DWORD)]
    user32.MonitorFromWindow.argtypes = [_H, wintypes.DWORD]
    user32.MonitorFromWindow.restype = wintypes.HANDLE


# ---------------------------------------------------------------- Win32 helpers
def window_rect(hwnd):
    r = wintypes.RECT()
    if not hwnd or not user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return 0, 0, 0, 0
    return r.left, r.top, r.right, r.bottom


def find_windows(title_part):
    """タイトルに title_part を含む可視トップレベルウィンドウ [(hwnd, title)]
    自分(このプログラム)の画面と、大きさの無い画面は除く"""
    import os
    found = []
    if not IS_WIN:
        return found
    me = os.getpid()
    EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _):
        if hwnd and user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                if title_part in buf.value:
                    pid = wintypes.DWORD()
                    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    l, t, r, b = window_rect(hwnd)
                    if pid.value != me and r - l > 200 and b - t > 200:
                        found.append((hwnd, buf.value))
        return True
    user32.EnumWindows(EnumProc(cb), 0)
    # 完全一致を優先
    found.sort(key=lambda x: (x[1] != title_part, len(x[1])))
    return found


class MONITORINFOEX(ctypes.Structure if IS_WIN else object):
    if IS_WIN:
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD),
                    ("szDevice", ctypes.c_wchar * 32)]


def _monitor_from_handle(hmon):
    mi = MONITORINFOEX()
    mi.cbSize = ctypes.sizeof(MONITORINFOEX)
    user32.GetMonitorInfoW(hmon, ctypes.byref(mi))
    dpi = 96
    try:
        x, y = ctypes.c_uint(), ctypes.c_uint()
        if ctypes.windll.shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(x), ctypes.byref(y)) == 0:
            dpi = x.value
    except Exception:
        pass
    r, w = mi.rcMonitor, mi.rcWork
    return {"width": r.right - r.left, "height": r.bottom - r.top, "dpi": dpi,
            "scale": round(dpi / 96 * 100), "device": mi.szDevice,
            "left": r.left, "top": r.top, "work_bottom": w.bottom}


def monitor_of(hwnd):
    """ウィンドウがあるモニターの {width,height,dpi,scale,device,...}"""
    return _monitor_from_handle(user32.MonitorFromWindow(hwnd, 2))


def all_monitors():
    mons = []
    Proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HANDLE, wintypes.HDC,
                              ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    def cb(hmon, hdc, rc, lp):
        mons.append(_monitor_from_handle(hmon))
        return True
    user32.EnumDisplayMonitors(None, None, Proc(cb), 0)
    return mons


def cursor_pos():
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def foreground():
    return user32.GetForegroundWindow()


_CLIP_OWNER = {"hwnd": None}


def _clip_owner():
    """クリップボードの持ち主にする見えない窓(メッセージ専用)。
    2026-10-29: 持ち主なし(OpenClipboard(NULL))で書くと SetClipboardData が黙って失敗する事があり、
    ブラウザから起動した時に文字が1つも入らなかった(区分・状態はキー入力なので入った)"""
    if _CLIP_OWNER["hwnd"]:
        return _CLIP_OWNER["hwnd"]
    try:
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                           ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                           wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
        h = user32.CreateWindowExW(0, "STATIC", "TechsInputClipboard", 0, 0, 0, 0, 0,
                                   wintypes.HWND(-3), None, None, None)     # HWND_MESSAGE
        _CLIP_OWNER["hwnd"] = h or None
    except Exception:
        _CLIP_OWNER["hwnd"] = None
    return _CLIP_OWNER["hwnd"]


def _set_clipboard_once(text):
    CF_UNICODETEXT, GMEM_MOVEABLE = 13, 0x0002
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalLock.restype = wintypes.LPVOID
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    data = text.encode("utf-16-le") + b"\x00\x00"
    owner = _clip_owner()
    for _ in range(40):                       # ほかのアプリ(クリップボード履歴・ブラウザ等)が開いている間は待つ
        if user32.OpenClipboard(owner):
            break
        time.sleep(0.05)
    else:
        raise RuntimeError("クリップボードを開けません(ほかのアプリが使用中)")
    try:
        user32.EmptyClipboard()
        h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not h:
            raise RuntimeError("メモリを確保できません")
        p = kernel32.GlobalLock(h)
        ctypes.memmove(p, data, len(data))
        kernel32.GlobalUnlock(h)
        if not user32.SetClipboardData(CF_UNICODETEXT, h):
            kernel32.GlobalFree(h)
            return False
        return True
    finally:
        user32.CloseClipboard()


def set_clipboard_text(text):
    """クリップボードに文字を置き、読み直して確かめる(入らなければ3回までやり直す)"""
    last = None
    for i in range(3):
        try:
            if _set_clipboard_once(text) and get_clipboard_text() == text:
                return
            last = f"読み直した内容が違う({get_clipboard_text()!r})"
        except RuntimeError as e:
            last = str(e)
        time.sleep(0.1 * (i + 1))
    raise Aborted(f"クリップボードに文字を置けませんでした: {last}")


def get_clipboard_text():
    CF_UNICODETEXT = 13
    user32.GetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalLock.restype = wintypes.LPVOID
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    if not user32.OpenClipboard(None):
        return None
    try:
        h = user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return None
        p = kernel32.GlobalLock(h)
        try:
            return ctypes.wstring_at(p)
        finally:
            kernel32.GlobalUnlock(h)
    except Exception:
        return None
    finally:
        user32.CloseClipboard()


def escape_keys(s):
    return "".join("{%s}" % c if c in "+^%~(){}[]" else c for c in s)


# ---------------------------------------------------------------- driver
class TechsDriver:
    def __init__(self, settings):
        self.s = settings
        self.t = settings["timing"]
        self.cal = None          # 位置合わせ（ウィンドウのあるモニター用。load_calibrationで決まる）
        self.cal_src = ""
        self.mon = None
        self.hwnd = None
        self.title = settings.get("window_title", "見積入力")

    # --- window
    def find_window(self):
        w = find_windows(self.title)
        self.hwnd = w[0][0] if w else None
        if self.hwnd:
            self.mon = monitor_of(self.hwnd)
            log.info("見積入力画面: rect=%s モニター=%sx%s 拡大%s%% (%s)", self.rect(), self.mon["width"],
                     self.mon["height"], self.mon["scale"], self.mon["device"])
        return self.hwnd is not None

    def load_calibration(self):
        """今ウィンドウがあるモニター用の位置合わせを読む。無ければ他のモニターの値を拡大率で換算した推定値"""
        import config as cfg
        self.cal, self.cal_src = cfg.load_calibration(self.mon)
        log.info("位置合わせ: %s", self.cal_src or "なし")
        return self.cal is not None

    def rect(self):
        return window_rect(self.hwnd)

    def activate(self):
        if not self.hwnd or not user32.IsWindow(self.hwnd):
            if not self.find_window():
                raise Aborted("見積入力画面が見つかりません")
        if user32.IsIconic(self.hwnd):
            user32.ShowWindow(self.hwnd, 9)  # SW_RESTORE
        try:
            from pywinauto.controls.hwndwrapper import HwndWrapper
            HwndWrapper(self.hwnd).set_focus()
        except Exception:
            user32.SetForegroundWindow(self.hwnd)
        time.sleep(self.t["activate"])
        if foreground() != self.hwnd:
            raise Aborted("見積入力画面を前面にできませんでした")

    def abs_pt(self, rel):
        l, t, _, _ = self.rect()
        return l + int(rel[0]), t + int(rel[1])

    def rel_from_abs(self, x, y):
        l, t, _, _ = self.rect()
        return [x - l, y - t]

    # --- safety
    def check_safe(self):
        import guard
        if guard.aborted():                      # キーボードが押された(安全装置)
            raise Aborted(guard.reason() or "キーボードが押されたため中断しました")
        x, y = cursor_pos()
        c = self.s.get("abort_corner_px", 5)
        # 中断の隅 = 見積入力画面があるモニターの左上隅(2026-10-29: 3画面で左や上にモニターがあると、
        # 座標が負になる場所全体が「左上隅」扱いになって止まっていたのを直す)
        ml, mt = (self.mon or {}).get("left", 0), (self.mon or {}).get("top", 0)
        if ml <= x <= ml + c and mt <= y <= mt + c:
            raise Aborted("マウスが画面左上隅に移動されたため中断しました")
        if foreground() != self.hwnd:
            raise Aborted("見積入力画面以外が操作されたため中断しました")

    def _techs_popup(self):
        """TECHSの確認画面(「画面が変更されています。登録しますか？」など)が前に出ていればそのタイトル、無ければ None。
        TECHS以外の画面が前に出ていれば中断"""
        fg = foreground()
        if not fg or fg == self.hwnd:
            return None
        pid_fg, pid_me = wintypes.DWORD(), wintypes.DWORD()
        user32.GetWindowThreadProcessId(fg, ctypes.byref(pid_fg))
        user32.GetWindowThreadProcessId(self.hwnd, ctypes.byref(pid_me))
        if pid_fg.value != pid_me.value:
            raise Aborted("見積入力画面以外が操作されたため中断しました")
        n = user32.GetWindowTextLengthW(fg)
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(fg, buf, n + 1)
        return buf.value or "(無題)"

    def _cancel_popup(self, when):
        """確認画面をEscで「キャンセル」（「はい」は絶対に押さない）。閉じなければ中断"""
        from pywinauto.keyboard import send_keys
        title = self._techs_popup()
        if title is None:
            return False
        log.warning("%sにTECHSの確認画面「%s」が出たのでEscでキャンセルします", when, title)
        send_keys("{ESC}")
        time.sleep(0.8)
        try:
            still = self._techs_popup()
        except Aborted:
            still = None          # 確認画面は閉じたが別の画面が前に出た → TECHSを前に戻す
        if still is not None:
            raise Aborted("TECHSの確認画面が出ています。「キャンセル」を押してから、もう一度実行してください（「はい」は押さないでください）")
        if foreground() != self.hwnd:
            self.activate()
        return True

    def enter_estimate_no(self):
        """見積No欄をクリックしてEnter（初期画面: 空の見積No → 見積日へ進み明細に入力できる状態になる）。
        すでに入力中の画面だと、クリックやEnterの時点でTECHSが「登録しますか？」を出す
        → Escでキャンセルし、Enterは押さずにそのまま続ける（もう入力できる状態のため）。戻り値: 説明文"""
        from pywinauto import mouse
        self.check_safe()
        mouse.click(button="left", coords=self.abs_pt(self.cal["estimate_no"]))
        time.sleep(0.8)
        if self._cancel_popup("見積No欄のクリック時"):
            return "入力中の画面だったので見積NoのEnterは省略（TECHSの「登録しますか？」はキャンセル）"
        from pywinauto.keyboard import send_keys
        send_keys("{ENTER}")
        time.sleep(1.0)
        if self._cancel_popup("見積NoのEnter後"):
            return "TECHSの「登録しますか？」はキャンセルしました"
        return ""

    # --- input primitives
    def key(self, keys, wait=None):
        from pywinauto.keyboard import send_keys
        self.check_safe()
        send_keys(keys, pause=0.02, with_spaces=True)
        time.sleep(self.t["after_key"] if wait is None else wait)
        self.check_safe()

    def paste(self, text):
        set_clipboard_text(text)
        self.key("^v", self.t["after_paste"])

    def type_text(self, text):
        self.key(escape_keys(text), self.t["after_paste"])

    def click(self, rel):
        from pywinauto import mouse
        self.check_safe()
        mouse.click(button="left", coords=self.abs_pt(rel))
        time.sleep(self.t["after_click"])

    # --- screen reading
    def _dark_count(self, bbox):
        from PIL import ImageGrab
        img = ImageGrab.grab(bbox=bbox, all_screens=True).convert("RGB")
        thr = self.s["pixel"]["dark_threshold"]
        return sum(1 for p in img.getdata() if max(p) < thr)

    def _has_text(self, bbox):
        return self._dark_count(bbox) >= self.s["pixel"]["min_dark_pixels"]

    def read_estimate_no(self):
        """見積No欄 → (表示用文字列, 入力ありか)"""
        x, y = self.abs_pt(self.cal["estimate_no"])
        try:
            if not self.s.get("use_uia", False):
                raise RuntimeError("UIA読取は無効（TECHSでは読めず遅いため）")
            from pywinauto import Desktop
            el = Desktop(backend="uia").from_point(x, y)
            if el.element_info.control_type == "Edit":
                try:
                    txt = el.get_value()
                except Exception:
                    txt = el.window_text()
                txt = (txt or "").strip()
                if txt:
                    return txt, True
        except Exception as e:
            log.debug("UIAで見積Noを読めず: %s", e)
        l, t, r, b = self.s["pixel"]["estimate_box"]
        has = self._has_text((x + l, y + t, x + r, y + b))
        return ("（入力あり・文字は読取不可）" if has else ""), has

    def pitch(self):
        """行の高さ。1行目と10行目の差÷9で求める（隣の行どうしだと1px の誤差が40行で1行分になるため）"""
        if self.cal.get("row10_kubun"):
            return (self.cal["row10_kubun"][1] - self.cal["row1_kubun"][1]) / 9
        return self.cal["row2_kubun"][1] - self.cal["row1_kubun"][1]

    def row_pt(self, col_rel, row):
        return [col_rel[0], round(col_rel[1] + self.pitch() * (row - 1))]

    def _work_bottom(self):
        """ウィンドウがあるモニタの作業領域の下端（タスクバーを除く）"""
        try:
            return monitor_of(self.hwnd)["work_bottom"]
        except Exception:
            return None

    def visible_rows(self):
        _, top, _, bottom = self.rect()
        wb = self._work_bottom()
        if wb:
            bottom = min(bottom, wb)
        p = self.pitch()
        # 下にファンクションキー列・メッセージ欄・横スクロールバーがあるので余裕を見る（実機で約8行分）
        limit = bottom - top - p * self.s.get("bottom_margin_rows", 8.5)
        n = int((limit - self.cal["row1_kubun"][1]) // p) + 1
        return max(n, 1)

    def detect_first_empty_row(self):
        """表示されている行のうち、最後に入力のある行の次の行番号（全部埋まっていれば None）
        画面は1回だけ取得して、各行の区分・品名セルに文字（暗い画素）があるかを見る"""
        from PIL import ImageGrab
        n = self.visible_rows()
        p = self.pitch()
        hw, hh = max(int(p * 0.9), 8), max(int(p * 0.3), 3)
        cols = [self.abs_pt(self.cal["row1_kubun"]), self.abs_pt(self.cal["row1_hinmei"])]
        x0 = min(c[0] for c in cols) - hw
        x1 = max(c[0] for c in cols) + hw
        y0 = cols[0][1] - hh
        y1 = round(cols[0][1] + p * (n - 1) + hh)
        img = ImageGrab.grab(bbox=(x0, y0, x1, y1), all_screens=True).convert("RGB")
        thr = self.s["pixel"]["dark_threshold"]
        need = self.s["pixel"]["min_dark_pixels"]
        last = 0
        for r in range(1, n + 1):
            for cx, cy in cols:
                yy = round(cy + p * (r - 1))
                box = (cx - hw - x0, yy - hh - y0, cx + hw - x0, yy + hh - y0)
                dark = sum(1 for px in img.crop(box).getdata() if max(px) < thr)
                if dark >= need:
                    last = r
                    break
        log.info("空き行判定: 最終入力行=%s 表示行数=%s rect=%s", last, n, self.rect())
        return (last + 1) if last < n else None, n

    # --- row input
    def goto_row(self, row):
        if row > self.visible_rows():
            raise Aborted(f"{row}行目は画面に表示されていません（画面を大きくするか、行数を減らしてください）")
        self.click(self.row_pt(self.cal["row1_kubun"], row))
        if self.s.get("after_click_keys"):
            self.key(self.s["after_click_keys"])

    def put_value(self, key, value):
        method = self.s.get("per_column_method", {}).get(key, self.s.get("input_method", "paste"))
        if method == "index":
            opts = self.s.get("combo_options", {}).get(key) or []
            # 実機確認: ↓で先頭が選ばれ、Homeで先頭へ戻る。Alt+↓は「最終データ」ボタンが動くので使わない
            # 速く送ると↓を取りこぼすので1キーごとに待つ
            if value in opts:
                w = self.t.get("combo_key", 0.3)
                self.key("{DOWN}", w)
                self.key("{HOME}", w)
                for _ in range(opts.index(value)):
                    self.key("{DOWN}", w)
                return
            log.warning("%s: 選択肢一覧に「%s」が無いため入力しません", key, value)
            return
        if method == "type" and value.isascii():
            self.type_text(value)
        else:
            self.paste(value)

    def input_row(self, row, values, order, start_col=0):
        """1行入力。start_col: 中断後の続き(その列の手前までは値を入れずEnterだけで進む)。
        self.cur_col = 今入れている列(中断した時にどこから続けるか)"""
        self.goto_row(row)
        self.cur_col = 0
        for idx, key in enumerate(order):
            self.cur_col = idx
            v = "" if key.startswith("_") else values.get(key, "")
            if v and idx >= start_col:
                log.info("  %s行目 %s = %s", row, key, v)
                self.put_value(key, v)
            self.key("{ENTER}")
            self.cur_col = idx + 1
        time.sleep(self.t["after_row"])
