"""テックス(TECHS-BK) 見積入力 自動入力

使い方:
  python main.py            入力フォルダのJSONを確認して実行
  python main.py --menu     設定メニュー（位置合わせ・Enter順序学習・初期値・ドライラン）
  python main.py --dry-run  画面を操作せず、入力予定の内容だけ表示
  python main.py --auto     確認を省いて実行（他プログラムからの呼び出し用・テスト段階）
  python main.py --file a.json [--done 済フォルダ] [--result 結果.json]
                            入力フォルダを使わず、渡されたJSONだけを入力（見積アプリの「自動入力」から。2026-10-29）
                            全明細を入力できた時だけ --done へ移す。結果を --result に書く
終了コード: 0=完了 / 1=中断・エラー / 2=入力データなし / 3=キャンセル
"""
import argparse
import logging
import os
import shutil
import sys
import time
from datetime import datetime

import config as cfg
import jsondata
import techs
from gui import UI, speak

log = logging.getLogger("main")
LABELS = cfg.COLUMN_LABEL
INPUT_FILES = None        # --file で渡されたJSON（入力フォルダの代わり）
LAST = {}                 # 今回の結果（--result に書く）


def setup_logging():
    cfg.LOG_DIR.mkdir(parents=True, exist_ok=True)
    fn = cfg.LOG_DIR / f"run_{datetime.now():%Y%m%d}.log"
    handlers = [logging.FileHandler(fn, encoding="utf-8")]
    if sys.stdout is not None:   # exe(画面のみ版)では標準出力が無い
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
                        handlers=handlers)


def ensure_folders():
    for d in (cfg.INPUT_DIR, cfg.DONE_DIR):
        d.mkdir(parents=True, exist_ok=True)


def move_to_done(path):
    dst = cfg.DONE_DIR / path.name
    if dst.exists():
        dst = cfg.DONE_DIR / f"{path.stem}_{datetime.now():%Y%m%d_%H%M%S}{path.suffix}"
    shutil.move(str(path), str(dst))
    log.info("済フォルダへ移動: %s", dst.name)
    return dst


# ================================================================ 共通
def load_batch():
    if INPUT_FILES is not None:
        files = [p for p in INPUT_FILES if p.exists()]
    else:
        files = jsondata.list_input_files(cfg.INPUT_DIR)
    return files, jsondata.load_batch(files, cfg.load_materials())


def order_keys(settings):
    return [k for k in settings["enter_order"] if not k.startswith("_")]


def batch_detail(batch, settings, start_row=None):
    lines = []
    for f in batch.files:
        if f["error"]:
            lines.append(f"× {f['path'].name}: {f['error']}（入力しません・移動しません）")
            continue
        en = f"  見積No指定: {f['estimate_no']}" if f["estimate_no"] else ""
        lines.append(f"■ {f['path'].name}  明細 {len(f['rows'])} 件{en}")
        order = set(settings["enter_order"])
        combos = settings.get("combo_options", {})
        methods = settings.get("per_column_method", {})
        fixed = settings.get("fixed_values", {})
        for r in f["rows"]:
            warns = list(r["warns"])
            for k, v in r["values"].items():
                if k in fixed:
                    if v != fixed[k]:
                        warns.append(f"{k}「{v}」は無視し、固定値「{fixed[k]}」で入力します")
                elif k not in order:
                    warns.append(f"「{LABELS.get(k, k)}」は画面でカーソルが止まらない列のため入力されません")
                elif methods.get(k) == "index" and v not in combos.get(k, []):
                    warns.append(f"{k}「{v}」は選択肢（{'/'.join(combos.get(k, []))}）にないため入力されません")
            for w in warns:
                lines.append(f"   ! {r['index']}件目: {w}")
    ens = {f["estimate_no"] for f in batch.ok_files if f["estimate_no"]}
    if len(ens) > 1:
        lines.append(f"! 見積Noの指定がファイルごとに異なります: {', '.join(sorted(ens))}")
    if not settings.get("enter_order_verified"):
        lines.append("! Enter順序が未確認です（推定値で入力します）。"
                     "初回は設定メニューの「Enter順序の学習」を先に行うことをおすすめします。")
    off = [LABELS.get(k, k) for k, on in (settings.get("input_enabled") or {}).items() if on is False]
    if off:
        lines.insert(0, "入力しない列（初期値の設定でチェックを外した列）: " + " / ".join(off) + "\n")
    fixed = settings.get("fixed_values", {})
    if fixed:
        lines.insert(0, "固定値: " + " / ".join(f"{k}={v}" for k, v in fixed.items()) + "\n")
    return "\n".join(lines)


def row_values(r, defaults, settings):
    """JSONの値 + 初期値 + 固定値（固定値が最優先）。「入力しない」にした列は空にする（JSONに値があっても入れない）"""
    v = jsondata.merge_defaults(r["values"], defaults, cfg.load_materials())
    v.update({k: str(x) for k, x in settings.get("fixed_values", {}).items() if str(x)})
    for k, on in (settings.get("input_enabled") or {}).items():
        if on is False and k not in settings.get("fixed_values", {}):
            v[k] = ""
    return v


def _edit_defaults_dialog(ui, settings, defaults, message, missing=()):
    """初期値の設定（全列＋入力する/しないのチェック）。チェックは毎回保存して次回も使う"""
    fixed = settings.get("fixed_values", {})
    keys = [k for k in order_keys(settings) if k not in fixed]
    en = settings.get("input_enabled") or {}
    combos = {k: v for k, v in settings.get("combo_options", {}).items()
              if settings.get("per_column_method", {}).get(k) == "index"}
    for k, v in {"区分": "製品", "状態": "未受注"}.items():      # 選択式の列は、空なら今までの固定値を初期値に
        if not defaults.get(k):
            defaults[k] = v
    vals, save, enabled = ui.edit_defaults(keys, LABELS, defaults, message,
                                           enabled={k: en.get(k, True) for k in keys}, missing=set(missing),
                                           choices=combos)
    if vals is None:
        return None
    settings["input_enabled"] = dict(en, **enabled)
    cfg.save_settings(settings)
    defaults.update(vals)
    if save:
        cfg.save_defaults(defaults)
    return defaults


def ask_defaults(ui, batch, settings, auto):
    """JSONに値が無い列について初期値をGUIで確認"""
    defaults = cfg.load_defaults()
    fixed = settings.get("fixed_values", {})
    keys = [k for k in order_keys(settings) if k not in fixed]
    missing = [k for k in keys if any(not r["values"].get(k) for _, r in batch.rows)]
    if not missing or auto:
        return defaults
    return _edit_defaults_dialog(ui, settings, defaults,
                                 "JSONに値が無い列があります。初期値と、入力する列を決めてください", missing)


# ================================================================ 実行
def run(ui, auto=False):
    settings = cfg.load_settings()
    files, batch = load_batch()
    if not files:
        msg = "入力フォルダにデータ(JSON)がありません"
        log.info(msg)
        if not auto:
            ui.info(msg, f"置き場所: {cfg.INPUT_DIR}")
        return 2
    rows = batch.rows
    LAST.update(total=len(rows), done=0, files=[str(p) for p in files], moved=[])
    if not rows:
        if not auto:
            ui.info("入力できる明細がありません", batch_detail(batch, settings))
        return 2

    drv = techs.TechsDriver(settings)
    sp = settings.get("speak", True)

    # 1) 見積入力画面があるか
    while not drv.find_window():
        speak("見積入力画面を開いてください", sp)
        if auto or ui.choose("画面がありません",
                             "TECHSの「見積入力」画面を開いてください（初期画面のままでOK）",
                             ["再確認", "中止"]) != "再確認":
            return 1

    # 1.5) このモニター用の位置合わせ（4K/2Kなどモニターごとに自動で切り替え）
    if not drv.load_calibration():
        if auto:
            log.error("このモニターの位置合わせがありません")
            return 1
        m = drv.mon
        if ui.choose("位置合わせ", f"このモニター（{m['width']}x{m['height']} 拡大{m['scale']}%）は"
                     "まだ位置合わせしていません。今行いますか？", ["位置合わせする", "やめる"]) != "位置合わせする":
            return 3
        if not calibrate(ui):
            return 3
        drv.find_window()
        if not drv.load_calibration():
            return 3

    # 2) 見積No: 空欄でよい。空なら見積No欄をクリックしてEnter（TECHSが入力できる状態になる）
    #    （2026-10-23 実機確認: 空の見積NoでEnter → 見積日へ進み、明細に入力できるようになる）
    try:
        log.info("見積入力画面を前面にします")
        drv.activate()
        est, filled = drv.read_estimate_no()
        log.info("見積No欄(画面の判定): %s", "入力あり" if filled else "空欄")
        # 2026-10-29: 判定に関係なく、毎回 見積No欄をクリックして Enter する。
        #   「入力あり」と誤判定して Enter を省くと、TECHS が入力できる状態にならず、区分・状態(キー操作)だけ入って
        #   品番・品名・金額(貼り付け)が全部空になった(17:02〜17:27 の失敗は全部この誤判定。成功した回は全部「空欄 → Enter」)。
        #   すでに入力中の画面なら TECHS が「登録しますか？」を出すが、enter_estimate_no が Esc でキャンセルして続ける。
        note = drv.enter_estimate_no()
        est = ("（入力あり と判定）" if filled else "（空欄）") + " → クリックとEnterで入力開始" + (f" ※{note}" if note else "")
    except techs.Aborted as e:
        log.warning(str(e))
        if auto:
            return 1
        if ui.choose("見積入力画面", f"見積入力画面を操作できませんでした: {e}",
                     ["続行", "中止"]) != "続行":
            return 3
        est = "（確認できず）"
    log.info("見積No: %s", est)

    # 3) 何行目から入力するか
    start, nvis = drv.detect_first_empty_row()
    log.info("開始行の検出: %s（表示行数 %s）", start, nvis)

    # 4) 初期値
    defaults = ask_defaults(ui, batch, settings, auto)
    if defaults is None:
        return 3

    # 5) 実行確認
    n = len(rows)
    if not auto:
        detail = (f"位置合わせ: {drv.cal_src}\n"
                  f"見積No（画面）: {est}\n"
                  f"開始行（検出）: {start if start else '空き行が見つかりません'}"
                  f" ／ 画面に見えている行数: {nvis}\n\n" + batch_detail(batch, settings))
        start = ui.confirm_run(f"明細 {n} 件（ファイル {len(batch.ok_files)} 個）あります、実行しますか？",
                               detail, start, nvis)
        if start is None:
            return 3
    elif start is None:
        log.error("空き行が見つかりません")
        return 1
    if start + n - 1 > nvis:
        msg = f"{start}行目から{n}件だと {start + n - 1} 行目まで必要ですが、画面に見えるのは {nvis} 行目までです"
        log.error(msg)
        if not auto:
            ui.info("行数が足りません", msg + "\n画面を最大化するか、JSONを分けてください。")
        return 1

    # 6) 入力
    order = settings["enter_order"]
    done_per_file = {}
    saved_clip = techs.get_clipboard_text()
    ui.progress_open(n)
    result = 0
    import guard
    meth = settings.get("per_column_method", {})
    guard.start(block_mouse=settings.get("block_mouse", True), max_block_sec=settings.get("max_block_sec", 1800),
                allow_type=settings.get("input_method") == "type" or "type" in meth.values())
    i, col = 0, 0                         # 中断後に続ける位置(何件目の何列目から)
    drv.cur_col = 0
    try:
        while True:
            try:
                drv.activate()
                while i < n:
                    f, r = rows[i]
                    row_no = start + i
                    ui.progress_set(i, f"{i + 1}/{n} 件目を入力中（{row_no}行目）")
                    if techs.foreground() != drv.hwnd:
                        drv.activate()
                    values = row_values(r, defaults, settings)
                    log.info("%s 行目 ← %s #%s%s", row_no, f["path"].name, r["index"],
                             f"（{col + 1}列目から続き）" if col else "")
                    drv.input_row(row_no, values, order, start_col=col)
                    done_per_file[f["path"]] = done_per_file.get(f["path"], 0) + 1
                    i, col = i + 1, 0
                    drv.cur_col = 0
                ui.progress_set(n, "完了")
                break
            except techs.Aborted as e:
                col = getattr(drv, "cur_col", 0) or 0
                log.warning("中断: %s（%s件目 %s列目）", e, i + 1, col + 1)
                guard.stop()              # 先に止める(下の画面を出している間に「最後の砦」が動かないように)
                ui.progress_close()
                speak("入力を中断しました", sp)
                ck = order[col] if col < len(order) else ""
                where = (f"{i + 1}件目（{start + i}行目）の「{LABELS.get(ck, ck)}」" if i < n else "最後")
                if auto or ui.choose("入力を中断しました",
                                     f"{e}\n\n入力済み: {i} / {n} 件。続行すると {where} から続けます。",
                                     ["続行", "終了"],
                                     detail="続行: 見積入力画面のその行の区分を押してから、止まった列まで値を入れずに進み、そこから入力します\n"
                                            "終了: ここでやめます。途中まで入力された行は画面で確認してください。"
                                            "ファイルは入力フォルダに残します（全件入力できたファイルだけ済フォルダへ移動）") != "続行":
                    result = 1
                    break
                ui.progress_open(n)
                guard.start(block_mouse=settings.get("block_mouse", True),
                            max_block_sec=settings.get("max_block_sec", 1800),
                            allow_type=settings.get("input_method") == "type" or "type" in meth.values())
    except Exception as e:
        result = 1
        log.exception("エラー")
        guard.stop()
        ui.progress_close()
        ui.info("エラーで停止しました", f"{type(e).__name__}: {e}\n\nログ: {cfg.LOG_DIR}")
    finally:
        guard.stop()
        ui.progress_close()
        if saved_clip is not None:
            try:
                techs.set_clipboard_text(saved_clip)
            except Exception:
                pass

    # 7) 済フォルダへ移動（全明細を入力できたファイルのみ）
    #    --file の時は「選んだ全行が完全に終わった時だけ」(途中で終了・エラー・読めない行があれば移さない。2026-10-29)
    LAST["done"] = sum(done_per_file.values())
    all_ok = result == 0 and LAST["done"] == n and len(batch.ok_files) == len(batch.files)
    for f in batch.ok_files:
        if done_per_file.get(f["path"], 0) == len(f["rows"]) and (INPUT_FILES is None or all_ok):
            LAST["moved"].append(str(move_to_done(f["path"])))
    if INPUT_FILES is not None and result == 0 and not all_ok:
        result = 1

    if result == 0:
        speak("入力が完了しました。内容を確認して登録してください", sp)
        if not auto:
            ui.info(f"{n} 件の入力が完了しました",
                    "画面の内容を確認してから、ご自身で「登録(F3)」を押してください。\n"
                    "（このプログラムは登録ボタンを押しません）")
    return result


# ================================================================ 位置合わせ
CAL_STEPS = [
    ("estimate_no", "「見積No.」の入力欄の左寄り（文字の始まるあたり）"),
    ("row1_kubun", "明細1行目の「区分」セルの中央"),
    ("row10_kubun", "明細10行目の「区分」セルの中央"),
    ("row1_hinmei", "明細1行目の「品名」セルの左寄り（文字の始まるあたり）"),
]


def calibrate(ui):
    settings = cfg.load_settings()
    drv = techs.TechsDriver(settings)
    if not drv.find_window():
        ui.info("TECHSの「見積入力」画面を開いてから行ってください")
        return False
    m = drv.mon
    exists = (cfg.CAL_DIR / f"{cfg.calib_key(m)}.json").exists()
    if ui.choose("位置合わせ",
                 f"【{cfg.monitor_label(m)}】用の位置を記録します"
                 + ("\n（このモニター用の記録があるので上書きします）" if exists else ""),
                 ["始める", "やめる"],
                 "・見積入力画面は、普段使う大きさ（できれば最大化）にしておいてください\n"
                 "・各手順で「OK」を押すと3秒数えます。その間にマウスを指定の場所に置いて待ってください\n"
                 "・TECHSを使うモニターに見積入力画面を置いて最大化してから始めてください\n"
                 "・記録はモニター（解像度・拡大率）ごとに保存され、次回から自動で切り替わります\n"
                 "・4K用と2K用を両方作るときは、見積入力画面をそれぞれのモニターに移して1回ずつ行います") != "始める":
        return False
    cal = {}
    for key, desc in CAL_STEPS:
        if ui.choose("位置合わせ", f"次: {desc}", ["OK", "やめる"]) != "OK":
            return False
        ui.countdown(f"マウスを\n{desc}\nに置いてください", 3)
        x, y = techs.cursor_pos()
        cal[key] = drv.rel_from_abs(x, y)
        log.info("位置合わせ %s = %s", key, cal[key])
    if cal["row10_kubun"][1] - cal["row1_kubun"][1] < 45:
        ui.info("1行目と10行目の位置が近すぎます。やり直してください")
        return False
    cfg.save_calibration(drv.mon, cal)
    log.info("位置合わせを保存: %s", cfg.calib_key(drv.mon))
    drv.cal, drv.cal_src = cal, "今記録した値"
    # 確認: マウスを各点へ動かして見せる
    if ui.choose("位置合わせ完了", "記録しました。マウスを各位置に動かして確認しますか？",
                 ["確認する", "しない"]) == "確認する":
        from pywinauto import mouse
        for key, desc in CAL_STEPS:
            mouse.move(coords=drv.abs_pt(cal[key]))
            time.sleep(1.0)
    drv2 = drv
    try:
        drv2.activate()
        est, filled = drv2.read_estimate_no()
        start, nvis = drv2.detect_first_empty_row()
        ui.info("判定テスト結果",
                f"見積No: {'入力あり ' + est if filled else '未入力'}\n"
                f"空いている最初の行: {start}\n画面に見えている行数: {nvis}\n\n"
                "実際の画面と違う場合は、もう一度位置合わせしてください。")
    except Exception as e:
        ui.info("判定テストでエラー", str(e))
    return True


# ================================================================ Enter順序の学習
def learn_order(ui):
    settings = cfg.load_settings()
    drv = techs.TechsDriver(settings)
    if not drv.find_window():
        ui.info("TECHSの「見積入力」画面を開いてから行ってください")
        return
    if not drv.load_calibration():
        ui.info("このモニターは先に位置合わせを行ってください")
        return
    drv.activate()
    start, nvis = drv.detect_first_empty_row()
    if ui.choose("Enter順序の学習",
                 f"空いている {start} 行目の「区分」から、Enterを1回ずつ押して止まる列を記録します",
                 ["始める", "やめる"],
                 "・値は入力しません（Enterを押すだけ）\n"
                 "・毎回、今カーソルがある列を一覧から選んでください\n"
                 "・計算で埋まる列や知らない列で止まった場合は「（入力しない列・自動計算列）」を選びます\n"
                 "・行の最後まで行ったら「記録して終了」、次の行に移ってしまったら「次の行に移った」\n"
                 "・終わったら画面は「クリア(F10)」等で戻してください（登録はしません）") != "始める":
        return
    options = cfg.COLUMN_KEYS + [cfg.SKIP_KEY]
    history = []
    try:
        drv.activate()
        drv.goto_row(start or 1)
        while True:
            act, key = ui.pick_column(len(history) + 1, history, options, LABELS)
            if act == "cancel":
                return
            if act in ("record", "record_end"):
                history.append(key)
            if act in ("record_end", "end"):
                break
            drv.activate()
            drv.key("{ENTER}", 0.3)
    except techs.Aborted as e:
        ui.info("中断しました", str(e))
        return
    if not history:
        return
    if ui.choose("学習結果", "この順番で保存しますか？", ["保存", "保存しない"],
                 " → ".join(LABELS.get(k, k) for k in history)) == "保存":
        settings["enter_order"] = history
        settings["enter_order_verified"] = True
        cfg.save_settings(settings)


# ================================================================ その他メニュー
def show_calibrations(ui):
    """位置合わせの登録状況（4K用・2K用など）と、今TECHSがあるモニター"""
    lines = []
    for name, m in cfg.list_calibrations():
        lines.append(f"・{cfg.monitor_label(m)}  PC={m.get('pc')}  記録日時={m.get('saved_at', '')}")
    if not lines:
        lines.append("（まだありません）")
    now = "見積入力画面が開いていません"
    drv = techs.TechsDriver(cfg.load_settings())
    if drv.find_window():
        drv.load_calibration()
        now = f"{cfg.monitor_label(drv.mon)} → {drv.cal_src or '未登録（位置合わせが必要）'}"
    mons = "\n".join(f"・{cfg.monitor_label(m)} ({m['device']})" for m in techs.all_monitors())
    ui.info("位置合わせの登録状況",
            f"このPC: {cfg.PC_NAME}\n今の見積入力画面: {now}\n\n"
            f"■ 登録済み\n" + "\n".join(lines) + f"\n\n■ このPCのモニター\n{mons}\n\n"
            "モニターごとに自動で切り替わります。未登録のモニターは、登録済みの値を拡大率で換算した推定値で動きます"
            "（ずれる場合はそのモニターで位置合わせしてください）。")


def edit_defaults(ui):
    settings = cfg.load_settings()
    d = cfg.load_defaults()
    _edit_defaults_dialog(ui, settings, d, "各列の初期値（JSONに値が無いとき使う）と、入力する列")


def dry_run_text():
    settings = cfg.load_settings()
    files, batch = load_batch()
    if not files:
        return "入力フォルダにデータ(JSON)がありません"
    defaults = cfg.load_defaults()
    mats = cfg.load_materials()
    out = [batch_detail(batch, settings), "", "---- 入力予定（Enter順） ----"]
    for i, (f, r) in enumerate(batch.rows, 1):
        v = row_values(r, defaults, settings)
        cells = [f"{LABELS.get(k, k)}={v[k]}" for k in settings["enter_order"] if v.get(k)]
        out.append(f"[{i}] {f['path'].name}#{r['index']}: " + " / ".join(cells))
    return "\n".join(out)


def dry_run(ui):
    ui.info("ドライラン（画面は操作しません）", dry_run_text())


def open_data(ui):
    if sys.platform == "win32":
        os.startfile(str(cfg.DATA_DIR))


def menu(ui):
    ui.menu([
        ("実行（入力フォルダを確認）", lambda: run(ui)),
        ("位置合わせ（今のモニター用）", lambda: calibrate(ui)),
        ("位置合わせの登録状況（4K / 2K）", lambda: show_calibrations(ui)),
        ("Enter順序の学習（最初に1回）", lambda: learn_order(ui)),
        ("初期値の設定", lambda: edit_defaults(ui)),
        ("ドライラン（入力予定の確認）", lambda: dry_run(ui)),
        ("DATAフォルダを開く", lambda: open_data(ui)),
    ])


def warn_old_exe(ui):
    """exeで動いているのに app の .py の方が新しい → exeの作り直しを促す（処理は続ける）"""
    if not getattr(sys, "frozen", False):
        return
    try:
        built = os.path.getmtime(sys.executable)
        newer = [p.name for p in cfg.APP_DIR.glob("*.py") if p.stat().st_mtime > built + 60]
        if newer:
            log.warning("exeより新しいプログラムがあります: %s", newer)
            ui.info("exeが古くなっています",
                    "プログラムが更新されていますが、exeが作り直されていません。\n"
                    "DATA\\tools\\exe作成.bat を実行してください（Pythonが入っているPCで1回だけ）。\n\n"
                    "このまま古いexeで続けます。")
    except Exception:
        pass


def selftest():
    """exe化した後の確認用。必要な部品を読み込めるか・フォルダが見えるかを書き出す"""
    out, ok = [], True
    out.append(f"frozen={getattr(sys, 'frozen', False)} exe={sys.executable}")
    out.append(f"DATA={cfg.DATA_DIR} 入力={cfg.INPUT_DIR.exists()} 済={cfg.DONE_DIR.exists()} PC={cfg.PC_NAME}")
    try:
        import ctypes
        ctx = ctypes.windll.user32.GetThreadDpiAwarenessContext()
        out.append(f"DPI awareness={ctypes.windll.user32.GetAwarenessFromDpiAwarenessContext(ctypes.c_void_p(ctx))}")
        for m in techs.all_monitors():
            out.append(f"monitor {m['device']} {m['width']}x{m['height']} dpi={m['dpi']} 拡大{m['scale']}% at({m['left']},{m['top']})")
        d = techs.TechsDriver(cfg.load_settings())
        if d.find_window():
            d.load_calibration()
            out.append(f"見積入力 rect={d.rect()} モニター={d.mon['width']}x{d.mon['height']} 拡大{d.mon['scale']}% 位置合わせ={d.cal_src}")
        else:
            out.append("見積入力画面: なし")
    except Exception as e:  # noqa
        out.append(f"monitor info error: {e}")
    for name, stmt in [("tkinter", "import tkinter; tkinter.Tk().destroy()"),
                       ("pywinauto.keyboard", "from pywinauto.keyboard import send_keys"),
                       ("pywinauto.mouse", "from pywinauto import mouse"),
                       ("hwndwrapper", "from pywinauto.controls.hwndwrapper import HwndWrapper"),
                       ("PIL.ImageGrab", "from PIL import ImageGrab; ImageGrab.grab(bbox=(0,0,10,10), all_screens=True)"),
                       ("clipboard", "techs.get_clipboard_text()"),
                       ("settings", "cfg.load_settings()"),
                       ("json", "jsondata.load_batch(jsondata.list_input_files(cfg.INPUT_DIR), cfg.load_materials())")]:
        try:
            exec(stmt, {"techs": techs, "cfg": cfg, "jsondata": jsondata})
            out.append(f"OK  {name}")
        except Exception as e:  # noqa
            ok = False
            out.append(f"NG  {name}: {type(e).__name__}: {e}")
    out.append("RESULT=" + ("OK" if ok else "NG"))
    (cfg.LOG_DIR / "selftest.txt").write_text("\n".join(out), encoding="utf-8")
    return 0 if ok else 1


def result_dict(code):
    """全行が終わって済フォルダへ移した時だけ ok=true"""
    return dict(LAST, code=code, ok=(code == 0 and bool(LAST.get("moved")) and LAST.get("done") == LAST.get("total")),
                at=datetime.now().isoformat(timespec="seconds"), pc=cfg.PC_NAME)


def write_result(path, code):
    """見積アプリが読む結果ファイル"""
    if not path:
        return
    import json
    r = result_dict(code)
    try:
        from pathlib import Path
        Path(path).write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        log.exception("結果ファイルを書けませんでした: %s", path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--menu", action="store_true")
    ap.add_argument("--auto", action="store_true", help="確認を省略（テスト段階）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--input", help="入力フォルダを指定（省略時は 入力フォルダ）")
    ap.add_argument("--done", help="済フォルダを指定（--input と一緒に）")
    ap.add_argument("--selftest", action="store_true", help="exeの部品が揃っているか確認して logs/selftest.txt に書く")
    ap.add_argument("--file", nargs="+", help="入力フォルダの代わりに、このJSONだけを入力（見積アプリから）")
    ap.add_argument("--result", help="結果(終了コード・入力できた行数・済フォルダへ移したファイル)をこのJSONに書く")
    ap.add_argument("--url", help="techsinput://run?server=...&job=...(ブラウザの「自動入力」から。見積アプリから入力データを受け取る)")
    ap.add_argument("--register", action="store_true", help="このPCで、ブラウザの「自動入力」からこの exe が起動するように登録する")
    ap.add_argument("--server", help="--register と一緒に: 登録した事をこの見積アプリ(http://…)に知らせる")
    a = ap.parse_args()
    global INPUT_FILES
    if a.file:
        from pathlib import Path
        INPUT_FILES = [Path(x) for x in a.file]
    if a.input:   # 他のプログラムやテストから、別の入力フォルダ/済フォルダを指定
        from pathlib import Path
        cfg.INPUT_DIR = Path(a.input)
        cfg.DONE_DIR = Path(a.done) if a.done else cfg.INPUT_DIR / "済"
    elif a.done:  # --file と一緒に、済フォルダだけ指定
        from pathlib import Path
        cfg.DONE_DIR = Path(a.done)

    techs.set_dpi_aware()
    setup_logging()
    ensure_folders()
    try:   # 異常終了したとき原因の場所を logs/crash.txt に残す
        import faulthandler
        faulthandler.enable(open(cfg.LOG_DIR / "crash.txt", "a", encoding="utf-8"))
    except Exception:
        pass

    import remote
    if not a.selftest:
        remote.register()        # 起動のたびに techsinput:// をこの exe に結び付け直す(このユーザーだけ。exe の場所が変わってもついていく)
    if a.register:
        ui = UI()
        cmd = remote.registered_command()
        told = remote.hello(a.server) if cmd and a.server else False
        ui.info("このPCで自動入力を使えるようにしました" if cmd else "登録できませんでした",
                ("見積アプリの画面(ブラウザ)で「自動入力」を押すと、このPCのテックスに入力されます。\n"
                 "初回はブラウザが「TechsInput を開きますか?」と聞くので、「常に許可」にチェックして「開く」を押してください。\n\n"
                 + ("見積アプリの「自動入力」ボタンに、このPCで使える印(●)が付きます(画面を読み込み直すと出ます)。\n\n" if told else "")
                 + f"登録内容: {cmd}") if cmd else "exe から実行してください(Python では登録しません)")
        return 0 if cmd else 1
    if a.selftest:
        return selftest()
    if a.dry_run and not a.menu:
        if sys.stdout is not None:
            print(dry_run_text())
            return 0
        ui = UI()
        dry_run(ui)
        return 0
    ui = UI()
    warn_old_exe(ui)
    try:
        if a.menu:
            menu(ui)
            return 0
        server = job = None
        if a.url:                 # ブラウザの「自動入力」から: 見積アプリから入力データを受け取る
            try:
                server, job = remote.parse_url(a.url)
                INPUT_FILES, info = remote.fetch_job(server, job)
            except Exception as e:  # noqa: BLE001
                log.exception("見積アプリから入力データを受け取れませんでした")
                ui.info("入力データを受け取れませんでした",
                        f"{e}\n\n見積アプリが動いているか、ネットワークにつながっているか確認して、もう一度「自動入力」を押してください。")
                if server and job:
                    remote.report(server, job, {"code": 1, "ok": False, "error": str(e), "pc": cfg.PC_NAME})
                return 1
            if info.get("done_dir"):
                from pathlib import Path
                dd = Path(info["done_dir"])
                if dd.is_dir():
                    cfg.DONE_DIR = dd
        log.info("==== 実行開始 auto=%s file=%s url=%s ====", a.auto, a.file, a.url)
        code = 1
        try:
            code = run(ui, auto=a.auto)
        finally:
            log.info("==== 終了 code=%s ====", code)
            write_result(a.result, code)
            if server and job:
                remote.report(server, job, result_dict(code))
        return code
    finally:
        try:
            ui.root.destroy()
        except Exception:
            pass


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        logging.getLogger("main").exception("想定外のエラーで終了しました")
        try:
            import traceback
            from tkinter import messagebox
            messagebox.showerror("テックス入力自動化", "エラーで終了しました。\n\n" + traceback.format_exc()[-1500:])
        except Exception:
            pass
        sys.exit(1)
