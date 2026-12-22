"""パス・設定・列定義・材質マスタの管理"""
import json
import copy
from pathlib import Path

import sys


def _find_data_dir():
    """DATAフォルダの場所。
    Python実行: DATA/app/config.py → DATA
    exe実行  : DATA/bin/TechsInput/TechsInput.exe → 上にたどって「DATA」フォルダ
    環境変数 TECHSINPUT_DATA があればそれ(見積アプリが exe をこのPCに写して起動する時。2026-10-29)"""
    import os
    env = os.environ.get("TECHSINPUT_DATA", "").strip().strip('"')
    if env and Path(env).is_dir():
        return Path(env)
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        for p in exe.parents:
            if p.name.upper() == "DATA":
                return p
        return exe.parent.parent.parent
    return Path(__file__).resolve().parent.parent


DATA_DIR = _find_data_dir()                     # テックス自動入力/DATA
APP_DIR = DATA_DIR / "app"
ROOT_DIR = DATA_DIR.parent                      # テックス自動入力（入力フォルダ・済フォルダがある所）
INPUT_DIR = ROOT_DIR / "入力フォルダ"
DONE_DIR = ROOT_DIR / "済フォルダ"
CONFIG_DIR = DATA_DIR / "config"
LOG_DIR = DATA_DIR / "logs"

SETTINGS_FILE = CONFIG_DIR / "settings.json"
DEFAULTS_FILE = CONFIG_DIR / "defaults.json"
MATERIALS_FILE = CONFIG_DIR / "materials.json"

SKIP_KEY = "_skip"
SKIP_LABEL = "（入力しない列・自動計算列）"

# 明細の列定義: (キー, 画面の見出し, 種類, JSONで受け付ける別名)
# 種類: combo=選択式 / text=文字 / num=数値 / material=材質(番号に変換)
COLUMNS = [
    ("区分", "区分", "combo", []),
    ("状態", "状態", "combo", []),
    ("品番", "品番・図番", "text", ["品番・図番", "図番", "品番図番"]),
    ("改訂", "改訂", "text", ["改訂番号", "rev"]),
    ("品名", "品名", "text", []),
    ("優先度", "優先度", "text", []),
    ("材質", "材質(番号)", "material", ["材料", "材質コード", "材料番号", "材質番号", "材質名"]),
    ("公差", "公差", "text", []),
    ("数量", "数量", "num", []),
    ("単位", "単位", "text", []),
    ("材料費単価", "材料費 単価", "num", ["材料費"]),
    ("材料費金額", "材料費 金額", "num", []),
    ("加工費単価", "加工費 単価", "num", ["加工費"]),
    ("加工費金額", "加工費 金額", "num", []),
    ("加工時間", "加工時間(分)", "num", ["加工時間(分)", "加工時間分"]),
    ("外注費単価", "外注費 単価", "num", ["外注費"]),
    ("外注費金額", "外注費 金額", "num", []),
    ("処理費単価", "処理費 単価", "num", ["処理費"]),
    ("処理費金額", "処理費 金額", "num", []),
    ("原価単価", "原価単価", "num", []),
    ("原価金額", "原価金額", "num", []),
    ("掛率", "掛率(原価単価)", "num", ["掛率原価単価"]),
    ("単価", "単価(売)", "num", ["売単価", "見積単価"]),
    ("金額", "金額(売)", "num", ["売金額"]),
    ("支給区分", "支給区分コード", "text", ["支給区分コード"]),
    ("入数", "入数", "num", []),
    ("備考コード", "備考コード", "text", []),
    ("備考", "備考", "text", []),
]
COLUMN_KEYS = [c[0] for c in COLUMNS]
COLUMN_LABEL = {c[0]: c[1] for c in COLUMNS}
COLUMN_KIND = {c[0]: c[2] for c in COLUMNS}
COLUMN_LABEL[SKIP_KEY] = SKIP_LABEL

# Enterキーで止まる列の順番（2026/10/23 実機で確認済み）
#   材質コードの次は「材質名」で止まる（自動表示されるので入力しない）
#   加工時間・原価単価・原価金額・粗利・粗利率では止まらない
#   備考の次でEnterを押すと次の行の区分へ移る
DEFAULT_ENTER_ORDER = [
    "区分", "状態", "品番", "改訂", "品名", "優先度", "材質", SKIP_KEY, "公差", "数量", "単位",
    "材料費単価", "材料費金額", "加工費単価", "加工費金額",
    "外注費単価", "外注費金額", "処理費単価", "処理費金額",
    "掛率", "単価", "金額", "支給区分", "入数", "備考コード", "備考",
]

SETTINGS_VERSION = 3

DEFAULT_SETTINGS = {
    "window_title": "見積入力",
    # 位置合わせ（TECHSウィンドウ左上からの相対座標・物理ピクセル）
    "calibration": {
        "estimate_no": None,   # 見積Noの入力欄（左寄り）
        "row1_kubun": None,    # 明細1行目の区分セル
        "row2_kubun": None,    # 明細2行目の区分セル
        "row1_hinmei": None,   # 明細1行目の品名セル
    },
    "settings_version": SETTINGS_VERSION,
    # 固定値: JSONの内容に関係なく常にこの値で入力する（JSONで書いても無視）
    # 固定値(2026-10-27 から空。区分・状態は初期値「製品」「未受注」として初期値の設定画面で選べる)
    "fixed_values": {},
    # 列ごとに「入力する/しない」(初期値の設定画面のチェックボックス。False の列はJSONに値があっても入力しない)
    "input_enabled": {},
    # 実行中は人のマウス操作を受け付けない(キーボードのどのキーでも即停止)。最長この秒数で自動解除
    "block_mouse": True,
    "max_block_sec": 1800,
    "enter_order": DEFAULT_ENTER_ORDER,
    "enter_order_verified": True,
    # 値の入れ方: paste=クリップボード貼付け / type=キー入力(半角英数のみ) / index=選択肢から↓キーで選ぶ
    # 区分・状態のプルダウンは貼り付け不可のため index（↓→Home→↓×番号）
    "input_method": "paste",
    "per_column_method": {"区分": "index", "状態": "index"},
    # index方式で使う選択肢の並び（画面のプルダウンの上から順）
    "combo_options": {
        "区分": ["製品", "部品", "構成小計", "小計", "メモ"],
        "状態": ["未受注", "受注", "失注", "保留"],
    },
    # セルをクリックした直後に押すキー（空=押さない。※Alt系・Fキーは画面のボタンが動くので使わない）
    "after_click_keys": "",
    "timing": {
        "activate": 0.6,
        "after_click": 0.35,
        "after_key": 0.12,
        "after_paste": 0.15,
        "after_row": 0.3,
        "combo_key": 0.3,   # プルダウン選択の1キーごとの待ち（短いと↓を取りこぼす）
    },
    "pixel": {
        "dark_threshold": 90,     # これより暗い画素を文字とみなす(0-255)
        "min_dark_pixels": 4,     # この数以上で「入力あり」
        "estimate_box": [-15, -5, 60, 5],  # 見積No判定範囲(基準点からの左,上,右,下)
    },
    "speak": True,
    "abort_corner_px": 5,   # マウスを画面左上隅のこの範囲に入れると中断
}


def _merge(base, over):
    out = copy.deepcopy(base)
    if isinstance(over, dict):
        for k, v in over.items():
            if isinstance(v, dict) and isinstance(out.get(k), dict):
                out[k] = _merge(out[k], v)
            else:
                out[k] = v
    return out


def _read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except FileNotFoundError:
        return copy.deepcopy(default)


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    tmp.replace(path)


import os
from datetime import datetime
PC_NAME = os.environ.get("COMPUTERNAME") or os.environ.get("HOSTNAME") or "unknown"
CAL_DIR = CONFIG_DIR / "calibration"   # 位置合わせ: PC×モニター(解像度・拡大率)ごとに1ファイル
CAL_KEYS = ["estimate_no", "row1_kubun", "row10_kubun", "row1_hinmei"]


def load_settings():
    saved = _read_json(SETTINGS_FILE, {})
    if saved and saved.get("settings_version", 1) < SETTINGS_VERSION:
        # 古い設定: 待ち時間などは残し、実機確認済みの入力ルールで置き換える
        for k in ("enter_order", "enter_order_verified", "per_column_method",
                  "combo_options", "after_click_keys", "settings_version"):
            saved.pop(k, None)
    had_cal = saved.pop("calibration", None) is not None
    s = _merge(DEFAULT_SETTINGS, saved)
    s.pop("calibration", None)
    if had_cal or saved.get("settings_version") != SETTINGS_VERSION or not SETTINGS_FILE.exists():
        save_settings(s)
    return s


def save_settings(s):
    s = copy.deepcopy(s)
    s.pop("calibration", None)
    _write_json(SETTINGS_FILE, s)


def monitor_label(m):
    """モニターの呼び名（4K / WQHD / 2K(フルHD) など）"""
    w = m.get("width", 0)
    name = "4K" if w >= 3800 else "WQHD(2.5K)" if w >= 2500 else "2K(フルHD)" if w >= 1900 else "その他"
    return f"{name} {m.get('width')}x{m.get('height')} 拡大{m.get('scale')}%"


def list_calibrations():
    """記録済みの位置合わせ [(ファイル名, meta)]"""
    out = []
    if CAL_DIR.exists():
        for g in sorted(CAL_DIR.glob("*.json")):
            d = _read_json(g, None) or {}
            if _valid(d.get("points", {})):
                out.append((g.name, d.get("meta", {})))
    return out


def calib_key(mon):
    return f"{PC_NAME}_{mon['width']}x{mon['height']}_{mon['scale']}pct"


def save_calibration(mon, points):
    data = {"meta": {"pc": PC_NAME, "width": mon["width"], "height": mon["height"],
                     "dpi": mon["dpi"], "scale": mon["scale"], "device": mon.get("device", ""),
                     "saved_at": datetime.now().isoformat(timespec="seconds")},
            "points": {k: [int(v[0]), int(v[1])] for k, v in points.items()}}
    _write_json(CAL_DIR / f"{calib_key(mon)}.json", data)


def _valid(points):
    try:
        base = ["estimate_no", "row1_kubun", "row1_hinmei"]
        if not all(points.get(k) for k in base):
            return False
        if points.get("row10_kubun"):
            return points["row10_kubun"][1] - points["row1_kubun"][1] >= 45
        return bool(points.get("row2_kubun")) and points["row2_kubun"][1] - points["row1_kubun"][1] >= 5
    except Exception:
        return False


def load_calibration(mon):
    """→ (位置dict or None, 説明文)
    1) このPC・このモニター(解像度と拡大率)で記録した値
    2) 無ければ、記録済みの別モニターの値を拡大率の比で換算した推定値（このPCの記録を優先）"""
    if not mon:
        return None, ""
    f = CAL_DIR / f"{calib_key(mon)}.json"
    d = _read_json(f, None)
    if d and _valid(d.get("points", {})):
        return d["points"], f"記録済み（{mon['width']}x{mon['height']} 拡大{mon['scale']}%）"
    cands = []
    for g in sorted(CAL_DIR.glob("*.json")) if CAL_DIR.exists() else []:
        x = _read_json(g, None) or {}
        m, pts = x.get("meta", {}), x.get("points", {})
        if m.get("dpi") and _valid(pts):
            cands.append((m.get("pc") != PC_NAME, m.get("dpi") != mon["dpi"], m.get("saved_at", ""), m, pts))
    if not cands:
        return None, ""
    cands.sort(key=lambda c: c[2], reverse=True)   # 新しい記録を優先
    cands.sort(key=lambda c: (c[0], c[1]))         # 同じPC・同じ拡大率を優先
    _, _, _, m, pts = cands[0]
    k = mon["dpi"] / m["dpi"]
    est = {kk: [round(v[0] * k), round(v[1] * k)] for kk, v in pts.items()}
    if "row10_kubun" not in est and "row2_kubun" in pts:   # 古い記録は1行目と2行目の差から10行目を作る
        est["row10_kubun"] = [est["row1_kubun"][0], round((pts["row1_kubun"][1] + (pts["row2_kubun"][1] - pts["row1_kubun"][1]) * 9) * k)]
    return est, (f"推定（{m.get('pc')} {m['width']}x{m['height']} 拡大{m['scale']}% の記録を "
                 f"×{k:.2f} で換算）。ずれる場合は設定→位置合わせ")


def load_defaults():
    d = _read_json(DEFAULTS_FILE, {})
    return {k: str(d.get(k, "")) for k in COLUMN_KEYS}


def save_defaults(d):
    _write_json(DEFAULTS_FILE, {k: d.get(k, "") for k in COLUMN_KEYS})


# 画面「材料番号をここから選択」より
DEFAULT_MATERIALS = [
    ["0001", "SS400"], ["0002", "S45C"], ["0003", "S55C"], ["0004", "SKロッド"],
    ["0005", "SK3"], ["0006", "SKD11"], ["0007", "DC53"], ["0008", "NAK55"],
    ["0009", "SCM440"], ["0010", "SUJ2"], ["0011", "快削真中"], ["0012", "真中"],
    ["0013", "砲金BC3"], ["0014", "砲金BC6"], ["0015", "S50C"], ["0016", "SKS3"],
    ["0020", "A5052"], ["0021", "A5056"], ["0022", "A5083"], ["0023", "YH75"],
    ["0024", "A1070"], ["0025", "A2017"], ["0030", "SUS303"], ["0031", "SUS304"],
    ["0032", "SUS316"], ["0033", "SUS316L"], ["0034", "SUS440"], ["0035", "SUS440C"],
    ["0040", "MCナイロン"], ["0041", "ジュラコンPOM"], ["0042", "プラスチック"],
    ["0043", "ニューライト"], ["0044", "PEEK"], ["0045", "テフロン"],
    ["0046", "ポリカーボネート"], ["0047", "ダンプラ"], ["0048", "A7075"],
    ["0049", "SPCC"], ["0050", "SUPRA"],
]


def load_materials():
    data = _read_json(MATERIALS_FILE, None)
    if data is None:
        data = {"説明": "材質マスタ。コードと名称を追加・修正できます。別名は aliases に。",
                "materials": [{"code": c, "name": n, "aliases": []} for c, n in DEFAULT_MATERIALS]}
        _write_json(MATERIALS_FILE, data)
    return data.get("materials", [])
