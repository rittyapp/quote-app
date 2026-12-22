"""tkinterの画面（確認・初期値・位置合わせ・Enter順序学習・進捗・メニュー）"""
import sys
import subprocess
import tkinter as tk
from tkinter import ttk

FONT = ("Meiryo UI", 10)
FONT_L = ("Meiryo UI", 12, "bold")


def speak(text, enabled=True):
    """Windows標準の音声でアナウンス（失敗しても無視）"""
    if not enabled or sys.platform != "win32":
        return
    ps = ("Add-Type -AssemblyName System.Speech; "
          "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
          f"$s.Speak('{text.replace(chr(39), '')}')")
    try:
        subprocess.Popen(["powershell", "-NoProfile", "-Command", ps],
                         creationflags=0x08000000)  # CREATE_NO_WINDOW
    except Exception:
        pass


class UI:
    def __init__(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("テックス入力自動化")
        try:
            ttk.Style().configure(".", font=FONT)
        except Exception:
            pass

    # ------------------------------------------------------------ helpers
    def _win(self, title):
        w = tk.Toplevel(self.root)
        w.title(title)
        w.attributes("-topmost", True)
        w.resizable(False, False)
        return w

    def _show_modal(self, w):
        w.update_idletasks()
        sw, sh = w.winfo_screenwidth(), w.winfo_screenheight()
        x = (sw - w.winfo_reqwidth()) // 2
        y = (sh - w.winfo_reqheight()) // 3
        w.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        w.lift()
        w.focus_force()
        try:
            w.grab_set()
        except tk.TclError:
            pass
        self.root.wait_window(w)

    def _detail_box(self, parent, detail, height=12):
        lines = detail.count("\n") + 1
        txt = tk.Text(parent, width=78, height=min(height, max(lines, 3)), font=("Meiryo UI", 9), wrap="word")
        txt.insert("1.0", detail)
        txt.configure(state="disabled")
        txt.pack(fill="both", expand=True, pady=(8, 0))

    # ------------------------------------------------------------ dialogs
    def choose(self, title, message, buttons, detail=None):
        w = self._win(title)
        res = {"v": None}
        f = ttk.Frame(w, padding=16)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text=message, font=FONT_L, wraplength=560, justify="left").pack(anchor="w")
        if detail:
            self._detail_box(f, detail)
        bf = ttk.Frame(f)
        bf.pack(anchor="e", pady=(14, 0))

        def pick(b):
            res["v"] = b
            w.destroy()
        for i, b in enumerate(buttons):
            btn = ttk.Button(bf, text=b, command=lambda b=b: pick(b))
            btn.pack(side="left", padx=4)
            if i == 0:
                btn.focus_set()
        w.bind("<Return>", lambda e: pick(buttons[0]))
        self._show_modal(w)
        return res["v"]

    def info(self, message, detail=None, title="テックス入力自動化"):
        self.choose(title, message, ["OK"], detail)

    def confirm_run(self, message, detail, start_row, max_row):
        """実行確認。開始行を変更可。戻り値: 開始行 or None"""
        w = self._win("実行確認")
        res = {"v": None}
        f = ttk.Frame(w, padding=16)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text=message, font=FONT_L).pack(anchor="w")
        self._detail_box(f, detail, height=16)
        rf = ttk.Frame(f)
        rf.pack(anchor="w", pady=(10, 0))
        ttk.Label(rf, text="入力を始める行:").pack(side="left")
        var = tk.StringVar(value=str(start_row or 1))
        tk.Spinbox(rf, from_=1, to=max(max_row, 1), textvariable=var, width=5, font=FONT).pack(side="left", padx=6)
        ttk.Label(rf, text="（自動検出した値。違っていれば直してください）").pack(side="left")
        bf = ttk.Frame(f)
        bf.pack(anchor="e", pady=(14, 0))

        def ok():
            try:
                res["v"] = int(var.get())
            except ValueError:
                return
            w.destroy()
        b = ttk.Button(bf, text="実行する", command=ok)
        b.pack(side="left", padx=4)
        ttk.Button(bf, text="キャンセル", command=w.destroy).pack(side="left", padx=4)
        b.focus_set()
        self._show_modal(w)
        return res["v"]

    def edit_defaults(self, keys, labels, current, message=None, enabled=None, missing=(), choices=None):
        """初期値の入力＋列ごとの「入力する/しない」。戻り値: (初期値dict, 初期値を保存するか, {列: 入力するか}) or (None, False, None)
        スクロールしないで全部見えるように、行数に合わせて2〜3列に分けて並べる"""
        w = self._win("初期値の設定")
        res = {"v": None, "save": False, "en": None}
        enabled = enabled or {}
        f = ttk.Frame(w, padding=16)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text=message or "JSONに値が無い列の初期値を決めてください", font=FONT_L).pack(anchor="w")
        ttk.Label(f, text="☑ 入力する ／ ☐ 入力しない（JSONに値があっても入れない）。チェックは次回も覚えています。\n"
                          "初期値: JSONに値が無い時に入れる値。空欄なら何も入力しない。 ★ = 今回JSONに値が無い列",
                  foreground="#555", justify="left").pack(anchor="w", pady=(2, 8))
        sh = w.winfo_screenheight()
        per_col = max(8, min(len(keys), (sh - 330) // 32))
        ncol = -(-len(keys) // per_col)
        per_col = -(-len(keys) // ncol)
        grid = ttk.Frame(f)
        grid.pack(fill="both", expand=True)
        vars_, chk = {}, {}
        for c in range(ncol):
            box = ttk.Frame(grid, padding=(0, 0, 18, 0))
            box.grid(row=0, column=c, sticky="n")
            ttk.Label(box, text="入力", foreground="#555").grid(row=0, column=0)
            ttk.Label(box, text="列", foreground="#555").grid(row=0, column=1, sticky="w")
            ttk.Label(box, text="初期値", foreground="#555").grid(row=0, column=2, sticky="w")
            for i, k in enumerate(keys[c * per_col:(c + 1) * per_col], start=1):
                cv = tk.BooleanVar(value=enabled.get(k, True))
                v = tk.StringVar(value=current.get(k, ""))
                if k in (choices or {}):            # TECHS側が選択式の列(区分・状態)は選択だけ
                    ent = ttk.Combobox(box, textvariable=v, values=[""] + list(choices[k]), width=16)
                    ent.configure(state="readonly")
                else:
                    ent = ttk.Entry(box, textvariable=v, width=18)
                lab = ttk.Label(box, text=("★ " if k in missing else "") + labels.get(k, k), width=16,
                                foreground="#b00" if k in missing else "")

                def sync(cv=cv, ent=ent, lab=lab):
                    on = "readonly" if isinstance(ent, ttk.Combobox) else "normal"
                    ent.configure(state=on if cv.get() else "disabled")
                ttk.Checkbutton(box, variable=cv, command=sync).grid(row=i, column=0, pady=2)
                lab.grid(row=i, column=1, sticky="w", pady=2)
                ent.grid(row=i, column=2, sticky="w", pady=2)
                sync()
                vars_[k], chk[k] = v, cv
        af = ttk.Frame(f)
        af.pack(anchor="w", pady=(10, 0))

        def set_all(on):
            for k, cv in chk.items():
                cv.set(on)
            for wdg in grid.winfo_children():
                for e in wdg.winfo_children():
                    if isinstance(e, ttk.Entry):           # Combobox も Entry の仲間
                        ro = "readonly" if isinstance(e, ttk.Combobox) else "normal"
                        e.configure(state=ro if on else "disabled")
        ttk.Button(af, text="全部入力する", command=lambda: set_all(True)).pack(side="left", padx=(0, 4))
        ttk.Button(af, text="全部入力しない", command=lambda: set_all(False)).pack(side="left", padx=4)
        save = tk.BooleanVar(value=True)
        ttk.Checkbutton(f, text="この初期値を次回も使う（保存）", variable=save).pack(anchor="w", pady=(10, 0))
        bf = ttk.Frame(f)
        bf.pack(anchor="e", pady=(10, 0))

        def ok():
            res["v"] = {k: v.get().strip() for k, v in vars_.items()}
            res["save"] = save.get()
            res["en"] = {k: bool(cv.get()) for k, cv in chk.items()}
            w.destroy()
        ttk.Button(bf, text="OK", command=ok).pack(side="left", padx=4)
        ttk.Button(bf, text="キャンセル", command=w.destroy).pack(side="left", padx=4)
        self._show_modal(w)
        return res["v"], res["save"], res["en"]

    def countdown(self, message, seconds=3):
        """カウントダウン表示（その間に利用者がマウスを合わせる）"""
        w = self._win("位置合わせ")
        lbl = ttk.Label(w, text="", font=FONT_L, padding=20, justify="center")
        lbl.pack()
        w.geometry("+20+20")
        state = {"n": seconds}

        def tick():
            if state["n"] <= 0:
                w.destroy()
                return
            lbl.configure(text=f"{message}\n\nあと {state['n']} 秒")
            state["n"] -= 1
            w.after(1000, tick)
        tick()
        self.root.wait_window(w)

    def pick_column(self, step, history, options, labels):
        """Enter順序学習の1ステップ。戻り値: ('record', key) / ('record_end', key) / ('end', None) / ('cancel', None)"""
        w = self._win("Enter順序の学習")
        res = {"v": ("cancel", None)}
        f = ttk.Frame(w, padding=16)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text=f"{step}番目：今、見積入力画面でカーソルがある列はどれですか？",
                  font=FONT_L).pack(anchor="w")
        if history:
            ttk.Label(f, text="これまで: " + " → ".join(labels.get(k, k) for k in history),
                      wraplength=600, foreground="#555").pack(anchor="w", pady=(4, 0))
        names = [labels.get(k, k) for k in options]
        var = tk.StringVar(value=names[0])
        cb = ttk.Combobox(f, values=names, textvariable=var, state="readonly", width=40, height=30)
        cb.pack(anchor="w", pady=10)
        bf = ttk.Frame(f)
        bf.pack(anchor="e")

        def sel():
            return options[names.index(var.get())]

        def set_(v):
            res["v"] = v
            w.destroy()
        ttk.Button(bf, text="記録してEnterを押す", command=lambda: set_(("record", sel()))).pack(side="left", padx=3)
        ttk.Button(bf, text="記録して終了（最後の列）", command=lambda: set_(("record_end", sel()))).pack(side="left", padx=3)
        ttk.Button(bf, text="次の行に移った（終了）", command=lambda: set_(("end", None))).pack(side="left", padx=3)
        ttk.Button(bf, text="中止", command=lambda: set_(("cancel", None))).pack(side="left", padx=3)
        w.geometry("+20+20")
        w.lift()
        w.focus_force()
        try:
            w.grab_set()
        except tk.TclError:
            pass
        self.root.wait_window(w)
        return res["v"]

    # ------------------------------------------------------------ progress
    def progress_open(self, total):
        w = tk.Toplevel(self.root)
        w.title("入力中")
        w.attributes("-topmost", True)
        w.overrideredirect(True)
        f = ttk.Frame(w, padding=10, relief="solid", borderwidth=1)
        f.pack()
        self._p_lbl = ttk.Label(f, text="準備中…", font=FONT_L)
        self._p_lbl.pack(anchor="w")
        self._p_bar = ttk.Progressbar(f, length=360, maximum=total)
        self._p_bar.pack(pady=6)
        ttk.Label(f, text="中断: キーボードのどのキーでも押す（実行中はマウスは使えません）",
                  foreground="#a00").pack(anchor="w")
        sw = w.winfo_screenwidth()
        w.update_idletasks()
        w.geometry(f"+{sw - w.winfo_reqwidth() - 30}+30")
        w.update()
        self._p_win = w

    def progress_set(self, done, text):
        self._p_lbl.configure(text=text)
        self._p_bar["value"] = done
        self._p_win.update()

    def progress_close(self):
        try:
            self._p_win.destroy()
        except Exception:
            pass

    # ------------------------------------------------------------ menu
    def menu(self, actions):
        """actions: [(ボタン名, 関数)]"""
        w = tk.Toplevel(self.root)
        w.title("テックス入力自動化 - 設定メニュー")
        w.resizable(False, False)
        f = ttk.Frame(w, padding=16)
        f.pack()
        ttk.Label(f, text="テックス入力自動化", font=FONT_L).pack(anchor="w", pady=(0, 10))
        for name, fn in actions:
            ttk.Button(f, text=name, width=36,
                       command=lambda fn=fn: (w.withdraw(), fn(), w.deiconify())).pack(pady=3)
        ttk.Button(f, text="閉じる", width=36, command=w.destroy).pack(pady=(12, 0))
        w.protocol("WM_DELETE_WINDOW", w.destroy)
        self.root.wait_window(w)
