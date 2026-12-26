"""見積エンジン(価格計算の正本)  — 図面JSON(事実) × config/estimate_rules.yaml(ルール) → 価格。

使い方:
    from quote.estimate import Estimator
    est = Estimator()                 # config/ を読む
    result = est.estimate(record_dict)  # record_dict["estimate"] に入れる dict を返す

設計の約束(AGENTS.md):
  * 価格・時間の数値はすべて config/*.yaml。ここにはロジックだけを書く
  * AI(LLM)は JSON の「事実」(材質・寸法・穴の数…)を埋めるだけ。価格はこのコードが決める
  * 足りない事実があれば推測で埋めず status=NEEDS_REVIEW と reasons を返す(価格は出せる範囲で出す)
  * 同じ JSON + 同じ config → 必ず同じ結果(冪等・再現可能)
"""
from __future__ import annotations

import bisect
import copy
import math
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import re
import yaml

from .normalize import CONFIG_DIR, Catalog

# 削る体積から時間を出す特徴(2026-12-20 ユーザー指示「重切削とかは体積取得してそれから〇分を算出」)
# 特徴キー → (体積の事実キー, 1cm³あたりの分, 1か所の固定分, 体積が無い時の推定割合(外形の体積に対して1か所あたり), 推定の上限割合)
VOLUME_FEATURES = {
    "heavy_cut_count": ("heavy_cut_volume_cm3", "heavy_cut_per_cm3", "heavy_cut_approach", "heavy_cut_ratio", "heavy_cut_ratio_max"),
    "light_cut_count": ("light_cut_volume_cm3", "light_cut_per_cm3", "light_cut_approach", "light_cut_ratio", "light_cut_ratio_max"),
}
# 特徴キー → (単位時間キー, 説明)。JSON features の数を数えたもの × 単位時間
PART_FEATURES: list[tuple[str, str, str]] = [
    ("heavy_cut_count", "heavy_cut_each", "重切削(形状の削り出し)"),   # 2026-10-23 ユーザー(Z0095-10-011「切削項目が無い」)
    ("light_cut_count", "light_cut_each", "軽切削"),
    ("step_count", "step_each", "段・切欠・輪郭"),
    ("pocket_count", "pocket_each", "ポケット・窓"),
    ("slot_count", "slot_each", "長穴・溝"),
    ("keyway_count", "keyway_each", "キー溝"),
    ("slit_count", "slit_each", "すり割り"),
    ("groove_count", "groove_each", "旋盤溝・逃げ"),
    ("thread_cut_count", "thread_cut_each", "ねじ切り"),
    ("taper_count", "taper_each", "テーパ"),
    ("knurl_count", "knurl_each", "ローレット"),
    ("chamfer_count", "chamfer_each", "指示面取り"),
    ("deep_hole_count", "deep_hole_each", "深穴"),
    ("hex_socket_count", "hex_socket_each", "六角穴"),
    ("helisert_count", "helisert_each", "ヘリサート"),
    ("tight_tolerance_dims", "tight_tol_each", "厳しい寸法公差"),
    ("lap_count", "lap_each", "ラップ"),
    ("buff_count", "buff_each", "バフ"),
    ("marking_count", "marking_each", "刻印・図番記入"),
    ("plug_glue_count", "plug_glue_each", "栓の接着"),
    ("insert_glue_count", "insert_glue_each", "埋込接着"),
]
RING_MM, BORE_MM = 10, 16          # 長さがこれ以下の丸物 = 薄い輪 / 径がこれを超える精密穴 = 中ぐり(2026-12-26)
HOLE_UNIT = {
    "through": "drill_each", "blind": "drill_each", "other": "drill_each",
    "tap": "tap_each", "reamer": "reamer_each", "pin": "pin_each", "counterbore": "counterbore_each",
}
HOLE_LABEL = {"through": "キリ穴", "blind": "止まり穴", "other": "穴", "tap": "タップ", "reamer": "リーマ・精密穴",
              "pin": "ピン穴", "counterbore": "座ぐり"}
SHEET_PM = ("sheet_flat", "sheet_bend", "sheet_weld")


def cut_weld_base(rec: dict) -> str:
    """切削溶接(cut_weld。2026-12-24 ユーザー指示)の、削る方の種類: 丸い素材があれば旋盤、角の素材や中心以外の穴があればフライス"""
    from .multi import parts
    ps, f = parts(rec), rec.get("features") or {}
    d = rec.get("dimensions") or {}
    turn = any(p.get("shape") in ("round", "pipe") for p in ps) if ps else bool(d.get("diameter_mm") and d.get("length_mm"))
    many = any(isinstance(h, dict) and str(h.get("count") or 1).isdigit() and int(h.get("count") or 1) > 1 for h in f.get("holes") or [] if not isinstance(f.get("holes"), dict))
    flat = any(p.get("shape") == "plate" for p in ps) or many or any(f.get(k) for k in ("pocket_count", "slot_count", "keyway_count", "faces_to_machine"))
    return ("lathe+mill" if flat else "lathe") if turn else "mill"

# 加工工程の分類(設定 → 補正値 →「加工工程の時間」で使う。2026-12-20 ユーザー指示)
RULE_CATEGORY = [
    ("段取り・準備", ("prep_", "setup_", "inspection_report")),
    ("外形・形状", ("base", "face_mill", "turn_", "heavy_cut", "light_cut", "step", "pocket", "slot", "keyway", "slit",
                 "groove", "thread_cut", "taper", "knurl", "chamfer", "contour")),
    ("穴", ("drill", "deep_hole", "tap", "reamer", "counterbore", "pin", "hex_socket", "helisert", "small_drill")),
    ("精度", ("tight_tol", "geo_tol")),
    ("研削・仕上げ", ("grind_", "lap", "buff")),
    ("板金", ("sheet_", "bend", "weld")),
    ("検査", ("inspection",)),
]
RULE_LABEL = {
    "prep_per_drawing": "図面確認・プログラム(図面1枚)", "prep_precision_extra": "精密品の追加準備", "setup_mill": "段取り(フライス・マシニング)1回",
    "setup_lathe": "段取り(旋盤)1回", "setup_grind": "段取り(研削)", "setup_resin": "段取り(樹脂)1回", "inspection_report": "検査表作成",
    "setup_sheet": "板金プログラム・段取り", "setup_bend_each": "曲げ段取り1種類", "setup_weld": "溶接段取り",
    "base": "基本(材取り・測定・バリ取り)フライス", "base_lathe": "基本(材取り・測定・バリ取り)旋盤", "inspection": "検査(1個)",
    "drill_each": "キリ穴・止まり穴1か所", "tap_each": "タップ1か所(下穴込み)", "reamer_each": "リーマ・精密穴1か所", "bore_each": "中ぐり1か所(φ16を超える精密穴)", "geo_tol_max": "幾何公差の上限(1個の合計。0=なし)", "counterbore_each": "座ぐり1か所",
    "pin_each": "ピン穴1か所", "geo_tol_each": "幾何公差1か所", "grind_cyl_each": "円筒研削1か所", "sheet_inspection": "板金の検査",
    "sheet_base": "板金 材料出し・バリ取り", "sheet_pierce_each": "板金 開け始め1か所", "sheet_tap_each": "板金 タップ1か所", "bend_each": "曲げ1か所",
    "weld_each": "溶接1か所", "clean_pack": "脱脂洗浄・クリーン梱包", "cut_piece": "切り出し1個", "fine_hole_edm_each": "細穴放電1穴",
}
for _k, _u, _l in PART_FEATURES:
    RULE_LABEL.setdefault(_u, _l + "1か所")
RULE_LABEL.update({"heavy_cut_per_cm3": "重切削 削る体積1cm³あたり", "heavy_cut_approach": "重切削 1か所の固定分(工具の出し入れ・仕上げ)",
                   "light_cut_per_cm3": "軽切削 削る体積1cm³あたり", "light_cut_approach": "軽切削 1か所の固定分",
                   "heavy_cut_each": "重切削1か所(寸法が無く体積を出せない時)", "light_cut_each": "軽切削1か所(寸法が無く体積を出せない時)"})


def rule_category(key: Optional[str]) -> str:
    for cat, pre in RULE_CATEGORY:
        if key and any(key.startswith(x) for x in pre):
            return cat
    return "その他"


SETUP_COUNT_DEFAULT = {"default": 2, "lathe_default": 2, "add": 0, "min": 1, "max": 0}
DRILL_KINDS = ("through", "blind", "other")      # キリで開ける穴(タップ・リーマ・座ぐり・ピンは別の単価)
DEEP_HOLE_MARK = "深穴注意"


def blank_parts(v) -> list:
    """features.blank_sizes_mm を [[板厚, 幅, 長さ], …] の一覧にする。
    1組 [3, 700, 146] でも、溶接物で部品ごと [[3, 700, 146], [3, 407, 300]] でも受ける(2026-11-25: 部品ごとの書き方で再計算が止まっていた)"""
    def f3(x):
        try:
            t = sorted(float(a) for a in x)
        except (TypeError, ValueError):
            return None
        return t if len(t) == 3 and all(a > 0 for a in t) else None
    if not isinstance(v, (list, tuple)) or not v:
        return []
    if all(isinstance(x, (list, tuple)) for x in v):
        return [p for p in (f3(x) for x in v) if p]
    p = f3(v)
    return [p] if p else []


def blank_equiv(v) -> Optional[list]:
    """展開寸法を材料計算用の1組 [板厚, 幅, 長さ] に。部品が複数なら 面積の合計が同じになる形
    (板厚 = 一番面積の大きい部品の板厚、長さ = 一番長い辺、幅 = 面積合計 ÷ 長さ)"""
    ps = blank_parts(v)
    if not ps:
        return None
    if len(ps) == 1:
        return ps[0]
    area = sum(p[1] * p[2] for p in ps)
    t = max(ps, key=lambda p: p[1] * p[2])[0]
    ln = max(p[2] for p in ps)
    return sorted([t, round(area / ln, 1), ln])


_THICK = (re.compile(r"(?:板厚|厚[みさ](?:指示)?)[^0-9]{0,4}(\d+(?:\.\d+)?)"), re.compile(r"(?<![A-Za-z0-9])t\s?=?\s?(\d+(?:\.\d+)?)"))


CALC_REV = "2026-12-24b"      # 計算の式(この py)を変えて、全部の図面を計算し直したい時に上げる(アプリが見つけて裏で少しずつ計算し直す)


def guess_blank(rec: dict) -> Optional[tuple]:
    """展開寸法が書かれていない曲げ物・箱物の、展開寸法の推定([板厚, 幅, 長さ], 説明)。要らない・出せない時は None。
    2026-12-22: 前は 外寸(幅×奥行×高さ)の塊として材料を計算していて、板厚1.5mm のカバーの材料が 59,172円になっていた。
    曲げ1 = L字、2 = コの字・Z、3 = 3辺、4以上と曲げ数の無い溶接物 = 5面の箱 として、外寸を広げる(曲げ1か所ごとに板厚×1.7を引く)"""
    f = rec.get("features") or {}
    if rec.get("process_main") not in ("sheet_bend", "sheet_weld") or blank_equiv(f.get("blank_sizes_mm")):
        return None
    try:
        s = sorted(float(x) for x in (rec.get("dimensions") or {}).get("finished_sizes") or [])
    except (TypeError, ValueError):
        return None
    if len(s) != 3 or s[0] <= 6:                          # 厚みが板のまま書いてある物は、そのままで正しい
        return None
    ev = (rec.get("extraction") or {}).get("evidence") or {}
    text = " ".join(str(x) for x in (ev.values() if isinstance(ev, dict) else [ev])) + " " + str((rec.get("material") or {}).get("grade_raw") or "")
    t = next((float(m.group(1)) for rx in _THICK for m in rx.finditer(text) if 0.3 <= float(m.group(1)) <= 12), None)
    known = t is not None
    t = t or 2.0
    a, b, c = s
    n = int(f.get("bend_count") or 0)
    if not n and rec.get("process_main") == "sheet_bend":
        n = 1
    k = 1.7 * t
    if n == 1:
        w, ln = a + b - k, c
    elif n == 2:
        w, ln = 2 * a + b - 2 * k, c
    elif n == 3:
        w, ln = 2 * a + b - 2 * k, c + a - k
    else:
        w, ln = 2 * a + b - 2 * k, c + 2 * a - 2 * k
    bl = [t, *sorted([round(w, 1), round(ln, 1)])]
    return bl, f"板金の展開寸法が未入力 → 外寸と曲げ{n or '不明'}か所から {bl[0]:g}×{bl[1]:g}×{bl[2]:g} と推定して計算" + ("" if known else "(板厚も不明のため 2mm と仮定)")


def _fnum(v) -> Optional[float]:
    try:
        x = float(str(v).replace("φ", "").replace("Φ", "").strip())
        return x if x > 0 else None
    except (TypeError, ValueError):
        return None


def _fmt(v) -> str:
    return "?" if v is None else (f"{v:g}")


def _drill_tier(d: Optional[float], sh: dict) -> Optional[dict]:
    """φ1.0未満のキリ穴の区分(estimate_rules.yaml time.small_holes.drill_tiers)。φ1.0以上・径不明は None(今までどおり)"""
    if d is None or d >= 1.0:
        return None
    for t in sh.get("drill_tiers") or []:
        m = float(t.get("min_dia") or 0)
        if d > m or (t.get("min_incl") and d == m):
            return t
    return None


def _is_edm(d: Optional[float], dep: Optional[float], sh: dict) -> bool:
    """放電で開けるか: φ0.5以下で深さ5D以上。径・深さが分からなければ今までどおり放電"""
    if d is None:
        return True
    if d > float(sh.get("edm_max_dia", 0.5)):
        return False
    return dep is None or dep >= float(sh.get("edm_min_ld", 5)) * d


def _deep_hole(d, dep, n, sh, add, reasons, rate) -> None:
    """深い穴: φ1〜2で10D超は1穴30分追加 / φ4以下で20D超は深穴の注意を書く(2026-10-29)"""
    if not d or not dep:
        return
    ld = dep / d
    de = sh.get("deep_extra") or {}
    if de and float(de["min_dia"]) <= d <= float(de["max_dia"]) and ld > float(de["over_ld"]):
        add("part", f"深い穴の追加 φ{_fmt(d)} 深さ{_fmt(dep)}({ld:.0f}D)", n * float(de["each"]), rate, count=n, unit=float(de["each"]))
    dw = sh.get("deep_warn") or {}
    if dw and d <= float(dw["max_dia"]) and ld > float(dw["over_ld"]):
        reasons.append(f"{DEEP_HOLE_MARK}: φ{_fmt(d)} 深さ{_fmt(dep)}({ld:.0f}D)は深穴加工。深さに注意(加工先への指示にも書く)")
PROCESS_LABEL = {
    "mill": "フライス", "lathe": "旋盤", "lathe+mill": "旋盤+フライス", "machining5": "5軸", "resin": "樹脂切削",
    "grind": "研削", "sheet_cut": "切断", "assembly": "組立", "other": "その他",
    "sheet_flat": "板金板物", "sheet_bend": "板金曲げ", "sheet_weld": "板金溶接", "cut_weld": "切削溶接",
}


def _process_label(rec: dict) -> str:
    """加工の分類。購入品(メーカー・型番が特定できた物)は「購入品追加工」(2026-12-11 ユーザー指示)"""
    base = PROCESS_LABEL.get(rec.get("process_main"), rec.get("process_main")) or ""
    p = rec.get("purchased") or {}
    if str(p.get("maker") or "").strip() and str(p.get("model") or "").strip():
        return "購入品追加工" + (f"({base})" if base else "")
    return base


def _flat_reasons(v) -> list:
    """review_reasons が入れ子の配列・文字列・辞書になっていても、文字列の並びにする(AIが形を崩すことがある)"""
    out = []
    if v is None:
        return out
    if isinstance(v, (list, tuple)):
        for x in v:
            out += _flat_reasons(x)
    elif isinstance(v, dict):
        t = v.get("reason") or v.get("text") or v.get("message")
        out.append(str(t) if t else str(v))
    elif str(v).strip():
        out.append(str(v))
    return out


def _load(d: Path, name: str) -> dict:
    p = d / name
    from . import fresh
    try:
        return fresh.yaml_load(p)
    except FileNotFoundError:
        return {}


def _g(d: dict | None, *keys, default=None):
    cur: Any = d or {}
    for k in keys:
        if not isinstance(cur, dict) or k not in cur or cur[k] is None:
            return default
        cur = cur[k]
    return cur


def _ceil_std(value: float, std: list[float]) -> float:
    i = bisect.bisect_left(std, value - 1e-9)
    return std[i] if i < len(std) else math.ceil(value)


def round_price(x: float, table: list[dict]) -> int:
    for row in table:
        if row.get("below") is None or x < row["below"]:
            u = row["unit"]
            return int(math.ceil(x / u - 1e-9) * u)
    return int(math.ceil(x))


class Estimator:
    def __init__(self, config_dir: Path | str = CONFIG_DIR):
        d = Path(config_dir)
        self.dir = d
        self.cat = Catalog(d)
        self.rules = _load(d, "estimate_rules.yaml")
        if d == CONFIG_DIR and not (d / "corrections.yaml").exists():      # サーバーごとの値。無ければ作る(2026-12-25)
            from . import corr_book
            corr_book.prepare()
        if d == CONFIG_DIR:
            from . import stock as _st
            _st.first_run()
        self.corr = _load(d, "corrections.yaml")
        self.ptimes = _load(d, "process_times.yaml") or {}   # 加工工程の時間(ユーザーが補正値の画面で決める。2026-12-20)
        from . import stock
        self.stock = stock.current() if d == CONFIG_DIR else {}      # 在庫の丸棒の価格表・旋盤の設定(サーバーごと。2026-12-25)
        self.surface_codes = {s["code"]: s for s in self.cat.processes.get("surface_treatments", [])}
        self.heat_codes = {s["code"]: s for s in self.cat.processes.get("heat_treatments", [])}

    # ------------------------------------------------------------------ 材料
    def stock_dims(self, rec: dict) -> tuple[Optional[str], Optional[list[float]], list[str]]:
        """完成寸法 + 仕入区分 → 購入素材の寸法。戻り値 (形状, 寸法, 理由)。"""
        reasons: list[str] = []
        m = rec.get("material", {})
        dims = rec.get("dimensions", {})
        form = m.get("supply_code")
        st = self.rules["stock"]
        shape = m.get("shape")
        if shape in ("round", "resin_rod", "hex") or (dims.get("diameter_mm") and dims.get("length_mm")):
            D, L = dims.get("diameter_mm"), dims.get("length_mm")
            if not (D and L):
                return "round", None, ["丸物の 直径/長さ が未入力"]
            r = st["round"].get(form) or st["round"]["ROUND_PEELED"]
            if form not in st["round"]:
                reasons.append(f"丸物の取り代ルールが無い仕入区分 {form} → ROUND_PEELED の取り代で計算")
            from . import stock
            Ds = D if stock.as_is(self, rec) else _ceil_std(D + r["dia_add"], st["round_std_mm"])      # みがき棒のまま使う軸は同じ直径
            return "round", [Ds, L + r["len_add"]], reasons
        sizes = sorted(dims.get("finished_sizes") or [])
        blank = blank_equiv((rec.get("features") or {}).get("blank_sizes_mm"))
        if rec.get("process_main") in SHEET_PM and blank:
            sizes = blank       # 板金は展開寸法(板厚×幅×長さ)で材料を取る。部品ごとの展開は面積を合計した1組にする
        elif rec.get("process_main") in SHEET_PM and rec.get("process_main") != "sheet_flat":
            reasons.append("板金の展開寸法(features.blank_sizes_mm)が未入力 → 完成寸法で材料を計算")
        if len(sizes) != 3:
            return "flat", None, ["完成寸法(3辺)が未入力"]
        r = st["flat"].get(form)
        if r is None:
            r = st["flat"]["HOT_CUT"]
            reasons.append(f"角物の取り代ルールが無い仕入区分 {form} → HOT_CUT の取り代で計算")
        t, w, l = (sizes[i] + r["add"][i] for i in range(3))
        if r.get("thickness_std"):
            # 2026-10-30: 完成の厚みがJISの規格板厚(10・12など)なら、板厚のまま買う(厚みは削らない)
            if ((self.rules.get("time") or {}).get("plate_rule") or {}).get("std_thickness") and self._std_thick(sizes[0]):
                t = sizes[0]
            else:
                t = _ceil_std(t, st["thickness_std_mm"])
        return "flat", sorted([t, w, l]), reasons

    def _std_thick(self, t) -> bool:
        """厚みがJISの規格板厚(estimate_rules.yaml stock.thickness_std_mm)と同じか"""
        try:
            return any(abs(float(t) - float(x)) < 0.01 for x in self.rules["stock"]["thickness_std_mm"])
        except (TypeError, ValueError, KeyError):
            return False

    @staticmethod
    def volume_cm3(shape: str, d: list[float]) -> float:
        if shape == "round":
            D, L = d
            return math.pi / 4 * D * D * L / 1000.0
        a, b, c = d
        return a * b * c / 1000.0

    @staticmethod
    def surface_dm2(rec: dict) -> Optional[float]:
        dims = rec.get("dimensions", {})
        if dims.get("diameter_mm") and dims.get("length_mm"):
            D, L = dims["diameter_mm"], dims["length_mm"]
            return (math.pi * D * L + 2 * math.pi / 4 * D * D) / 1e4
        s = sorted(dims.get("finished_sizes") or [])
        if len(s) == 3:
            a, b, c = s
            return 2 * (a * b + b * c + a * c) / 1e4
        return None

    def outer_volume_cm3(self, rec: dict) -> Optional[float]:
        """外形(仕上がりの外寸)の体積 cm³。丸物は π/4·D²·L、角物は3辺の積"""
        dims = rec.get("dimensions", {}) or {}
        try:
            if dims.get("diameter_mm") and dims.get("length_mm"):
                return self.volume_cm3("round", [float(dims["diameter_mm"]), float(dims["length_mm"])])
            s = sorted(float(x) for x in dims.get("finished_sizes") or [])
            return self.volume_cm3("flat", s) if len(s) == 3 else None
        except (TypeError, ValueError):
            return None

    def _volume_cut(self, rec: dict, f: dict, key: str, n, label: str, pp: dict, rate: str, mf: float, add, reasons: list) -> bool:
        """重切削・軽切削を「削る体積」から計算する。分 = か所 × 1か所の固定分 + 削る体積(cm³) × 1cm³あたりの分。
        削る体積は AI が読んだ features.<…>_volume_cm3(削る部分の 幅×長さ×深さ の合計)。無ければ 外形の体積 × 割合 × か所 で推定。
        どちらも出せない(寸法が無い)時は False(1か所の分 × か所 で計算する)"""
        vkey, perk, appk, ratk, capk = VOLUME_FEATURES[key]
        if pp.get(perk) is None:
            return False
        try:
            n = float(n)
            vol = f.get(vkey)
            vol = float(vol) if vol not in (None, "") else None
        except (TypeError, ValueError):
            vol = None
        src = "図面から読んだ削る体積"
        if vol is None:
            outer = self.outer_volume_cm3(rec)
            if not outer:
                return False
            vol = outer * min(float(pp.get(ratk) or 0) * n, float(pp.get(capk) or 1))
            src = f"外形の体積 {outer:.0f}cm³ からの推定"
            # 推定の時は 1か所の分(重切削15分・軽切削5分。2026-10-23 ユーザー指示)を超えない。大きい板で1枚30時間になっていた(2026-12-22)
            each, per0, app0 = pp.get(key.replace("_count", "_each")), float(pp[perk]), float(pp.get(appk) or 0)
            if each and per0 > 0 and vol > n * max(0.0, float(each) - app0) / per0:
                vol = n * max(0.0, float(each) - app0) / per0
                src += f"(1か所 {float(each):g}分までに抑えた。削る体積を読めば正確になる)"
            # 要確認(reasons)にはしない: 前に読んだ図面が全部「要確認」に変わるため。推定であることは図面詳細の工程に出す
        per, app = float(pp[perk]), float(pp.get(appk) or 0)
        minutes = n * app + vol * per
        add("part", label, minutes, rate, mf, count=int(n) if float(n).is_integer() else n, unit=round(minutes / n, 3) if n else None, rule=perk,
            extra={"vol_cm3": round(vol, 2), "per_cm3": per, "per_rule": perk, "approach": app, "approach_rule": appk, "vol_src": src})
        return True

    def finished_weight_g(self, rec: dict) -> Optional[float]:
        dims = rec.get("dimensions", {})
        dens = self.cat.density(rec.get("material", {}).get("grade") or "")
        if not dens:
            return None
        if dims.get("diameter_mm") and dims.get("length_mm"):
            return self.volume_cm3("round", [dims["diameter_mm"], dims["length_mm"]]) * dens
        s = sorted(dims.get("finished_sizes") or [])
        return self.volume_cm3("flat", s) * dens if len(s) == 3 else None

    def material_cost(self, rec: dict, reasons: list[str]) -> dict:
        m = rec.get("material", {})
        grade, form = m.get("grade"), m.get("supply_code")
        out: dict[str, Any] = {"grade": grade, "supply_code": form}
        if rec.get("process_main") == "assembly":
            out.update({"yen_per_piece": 0, "note": "組立図: 材料は各部品図で計上"})
            return out
        if not grade:
            reasons.append("材質が未確定")
            return out
        dens, base = self.cat.density(grade), self.cat.base_price(grade)
        if dens is None or base is None:
            reasons.append(f"materials.yaml に材質 {grade} の比重/基準単価が無い")
            return out
        if not form:
            reasons.append("仕入区分(material.supply_code)が未確定")
            return out
        k1 = self.cat.k1(form)
        if k1 is None:
            reasons.append(f"仕入区分 {form} の k1 が未設定")
            return out
        shape, sd, rs = self.stock_dims(rec)
        reasons += rs
        if not sd:
            return out
        kg = self.volume_cm3(shape, sd) * dens / 1000.0
        k2 = 1.0
        for b in self.cat.pricing.get("k2_bands", []):
            if kg <= b["max_kg"]:
                k2 = float(b["k"])
                break
        k3 = float(_g(self.cat.materials, "market", "market_factor", default=1.0))
        f = self.cat.supply_by_code.get(form, {})
        cut_fee = float(f.get("cut_fee_yen") or _g(self.cat.pricing, "fixed_fees", "cut_per_piece", default=0) or 0)
        body = kg * base * k1 * k2 * k3
        # r6: フライス仕上げ材(2F/4F/6F)は「材料(重量×単価)+ 面のフライス賃(面積×円/dm²)」の足し算。
        #     6面フライスの手間は材質の単価に比例しないため(実績: 松本商店 S50C 6F 15×130×240 @2,600)
        mill_fee, mill_dm2 = 0.0, 0.0
        faces = f.get("mill_faces")
        rate = _g(self.cat.pricing, "mill_fee", "yen_per_dm2")
        if faces and rate and shape == "flat" and len(sd) == 3:
            t, w, l = sorted(sd)
            area = {"TB": 2 * w * l, "WS": 2 * t * l, "LS": 2 * t * w}
            mill_dm2 = sum(area[x] for x in faces) / 1e4
            mill_fee = mill_dm2 * float(rate) + float(_g(self.cat.pricing, "mill_fee", "per_piece", default=0) or 0)
        min_price = float(self.rules.get("material_min_price_yen", 0)) if k1 > 0 else 0.0
        price = max(body + mill_fee + cut_fee, min_price)
        out.update({"stock_shape": shape, "stock_dims_mm": [round(x, 2) for x in sd], "stock_kg": round(kg, 4),
                    "density": dens, "base_yen_per_kg": base, "k1": k1, "k2": k2, "k3": k3, "cut_fee": cut_fee,
                    "mill_faces": faces, "mill_dm2": round(mill_dm2, 2), "mill_fee": round(mill_fee),
                    "min_price": min_price, "yen_per_piece": round(price)})
        return out

    # ------------------------------------------------------------------ 加工
    @staticmethod
    def _totals(items, rates, pm, mf0, sf, qty) -> dict:
        lot_yen = sum(i["minutes"] * rates[i["rate"]] / 60 for i in items if i["kind"] == "lot")
        part_yen = sum(i["minutes"] * rates[i["rate"]] / 60 for i in items if i["kind"] == "part")
        for i in items:
            i["yen"] = round(i["minutes"] * rates[i["rate"]] / 60)
        return {
            "process_main": pm, "material_time_factor": mf0, "size_factor": sf, "items": items,
            "lot_minutes": round(sum(i["minutes"] for i in items if i["kind"] == "lot"), 1),
            "part_minutes": round(sum(i["minutes"] for i in items if i["kind"] == "part"), 1),
            "lot_yen": round(lot_yen), "part_yen": round(part_yen),
            "yen_per_piece": round(part_yen + lot_yen / qty),
        }

    def _sheet_machining(self, rec, f, pl, pp, sf, add, items, reasons):
        """板金(板物・曲げ・溶接)の時間。r8 で追加(ユーザー 2026-10-22)。値は general の仮値で実績により直す。"""
        pm = rec.get("process_main")
        add("lot", "板金プログラム・段取り", pl["setup_sheet"], "SHEET")
        bends = 0 if pm == "sheet_flat" else int(f.get("bend_count") or 0)   # 板物は曲げなし
        if pm == "sheet_bend" and not bends:
            reasons.append("板金曲げなのに曲げ数(features.bend_count)が未入力 → 1か所で計算")
            bends = 1
        if bends:
            kinds = int(f.get("bend_setups") or min(bends, 3))
            add("lot", "曲げ段取り", pl["setup_bend_each"] * kinds, "BEND", count=kinds, unit=pl["setup_bend_each"])
        welds_mm, welds_n = float(f.get("weld_length_mm") or 0), int(f.get("weld_count") or 0)
        if pm == "sheet_weld":
            add("lot", "溶接段取り", pl["setup_weld"], "WELD")
            if not (welds_mm or welds_n):
                reasons.append("板金溶接なのに溶接量(features.weld_length_mm か weld_count)が未入力 → 2か所で計算")
                welds_n = 2
        add("part", "材料出し・バリ取り", pp["sheet_base"], "SHEET", sf)
        holes = f.get("holes") or []
        cut = f.get("cut_length_mm")
        if not cut:
            ps = blank_parts(f.get("blank_sizes_mm")) or blank_parts((rec.get("dimensions") or {}).get("finished_sizes"))
            cut = sum(2 * (b[1] + b[2]) for b in ps)            # 部品ごとの展開なら、それぞれの外周を足す
            cut += sum(math.pi * float(h.get("dia_mm") or 5) * int(h.get("count") or 1) for h in holes)
            cut += 2 * float(f.get("slot_depth_mm") or 10) * int(f.get("slot_count") or 0)
        add("part", f"切り抜き(切断長さ約{cut:.0f}mm)", cut / 100 * pp["sheet_cut_per_100mm"], "SHEET", sf)
        pierce = sum(int(h.get("count") or 1) for h in holes) + int(f.get("slot_count") or 0)
        if pierce:
            add("part", "穴・溝の開け始め", pierce * pp["sheet_pierce_each"], "SHEET", sf, count=pierce, unit=pp["sheet_pierce_each"])
        taps = sum(int(h.get("count") or 1) for h in holes if h.get("kind") == "tap")
        if taps:
            u = pp.get("sheet_tap_each", pp["tap_each"])
            add("part", "タップ", taps * u, "SHEET", sf, count=taps, unit=u)
        if bends:
            add("part", "曲げ", bends * pp["bend_each"], "BEND", sf, count=bends, unit=pp["bend_each"])
        if welds_mm:
            add("part", f"溶接({welds_mm:.0f}mm)", welds_mm / 10 * pp["weld_per_10mm"], "WELD", sf)
        elif welds_n:
            add("part", "溶接", welds_n * pp["weld_each"], "WELD", sf, count=welds_n, unit=pp["weld_each"])
        add("part", "検査", pp.get("sheet_inspection", pp["inspection"]), "INSPECTION", sf, rule="sheet_inspection")

    def machining(self, rec: dict, qty: int, reasons: list[str]) -> dict:
        from . import partial
        by_part = partial.machining_parts(self, rec, qty, reasons)          # 部品ごとに加工が書いてある溶接品など(2026-12-25)
        if by_part:
            return by_part
        T = self.rules["time"]
        base_ov = {k: float(v) for k, v in ((self.ptimes.get("base") or {}).items()) if v not in (None, "")}
        pl = {**T["per_lot"], **{k: v for k, v in base_ov.items() if k in T["per_lot"]}}
        pp = {**T["per_part"], **{k: v for k, v in base_ov.items() if k in T["per_part"]}}
        variants = {str(k): float(v) for k, v in ((self.ptimes.get("variants") or {}).items()) if v not in (None, "")}
        # この図面だけの1か所の分(図面詳細で「この図面だけ」を選んだ・ロックした。2026-12-21 ユーザー指示)。全体の値より優先
        dvar = {str(k): float(v) for k, v in (((rec.get("adjust") or {}).get("unit_minutes") or {}).items()) if v not in (None, "")}
        sc = {**SETUP_COUNT_DEFAULT, **(self.ptimes.get("setup_count") or {})}
        rates = self.rules["charge_rates"]
        f = rec.get("features", {}) or {}
        pm = pm0 = rec.get("process_main") or "other"
        if pm == "cut_weld":                       # 切削溶接: 削る分は旋盤・フライスと同じに数え、最後に溶接を足す
            pm = cut_weld_base(rec)
        main = self.rules["main_rate"].get(pm, "MACHINING")
        grade = rec.get("material", {}).get("grade")
        mf0 = T["material_factor"].get(grade, T["material_factor"]["default"])
        dims0 = rec.get("dimensions", {})
        maxdim = max([*(dims0.get("finished_sizes") or []), dims0.get("diameter_mm") or 0, dims0.get("length_mm") or 0] or [0])
        sf = 1.0
        for b in T.get("size_factor", []):
            if maxdim <= b["max_mm"]:
                sf = float(b["k"])
                break
        mf = mf0 * sf          # 1個あたりの時間係数 = 材質係数 × 大きさ係数
        lf = 1.0               # ロット(準備・段取り)の大きさ係数。小物は段取りも軽い(r5)
        for b in T.get("lot_size_factor", []):
            if maxdim <= b["max_mm"]:
                lf = float(b["k"])
                break
        items: list[dict] = []

        def add(kind: str, name: str, minutes: float, rate_code: str, factor: Optional[float] = None, count=None, unit=None, detail: str = "",
                rule: Optional[str] = None, extra: Optional[dict] = None):
            if factor is None:                     # 係数の指定なし: ロットは大きさ係数、1個は1.0。1.0 を渡せば係数なし(指示の分そのまま)
                factor = lf if kind == "lot" else 1.0
            # 種類(工程名+条件。数は除く)ごとに人が決めた1か所の分(設定 → 補正値 →「加工工程の時間」。2026-12-20)
            vkey = name + ("|" + re.sub(r"\s*×\d+$", "", detail).strip() if detail and re.sub(r"\s*×\d+$", "", detail).strip() else "")
            unit_rule = unit if unit is not None else (minutes / count if count else minutes)
            user_unit = vkey in variants or vkey in dvar
            if user_unit:
                unit = dvar[vkey] if vkey in dvar else variants[vkey]
                minutes = (count or 1) * unit
            if minutes <= 0:
                return
            it = {"kind": kind, "name": name, "count": count, "unit_min": unit if unit is not None else (round(minutes / count, 3) if count else None),
                  "minutes": round(minutes * factor, 2), "rate": rate_code, "factor": factor,
                  "vkey": vkey, "rule": rule, "unit_rule": round(unit_rule, 3) if unit_rule is not None else None}
            if user_unit:
                it["user_unit"] = True
            if vkey in dvar:
                it["drawing_unit"] = True
            if extra and not user_unit:             # 体積から出した工程(重切削・軽切削)の内訳。2026-12-20
                it.update(extra)
            if detail:                             # 同じ名前の工程を見分ける条件(穴径・深さ・数。2026-11-04)。分の手入力のキーにも使う
                it["detail"] = detail
                it["key"] = f"{kind}:{name}|{detail}"
            items.append(it)

        if pm in SHEET_PM:
            self._sheet_machining(rec, f, pl, pp, sf, add, items, reasons)
            return self._totals(items, rates, pm, mf0, sf, qty)

        # ---- ロット(段取り)----
        if pm not in ("sheet_cut", "assembly"):
            add("lot", "図面確認・プログラム", pl["prep_per_drawing"], main, rule="prep_per_drawing")
            if rec.get("precision_class") in ("precision", "ultra"):
                add("lot", "精密品の追加準備", pl["prep_precision_extra"], main, rule="prep_precision_extra")
        setups = f.get("setups_estimated")
        if setups is None and pm not in ("sheet_cut", "assembly"):
            setups = int(sc.get("default") or 0)
            reasons.append(f"段取り数(features.setups_estimated)が未入力 → {setups}回で計算(設定 → 補正値 → 段取りの数え方)")
        elif setups is not None:                   # 段取りの数え方(読み取った回数 + 足す回数、下限・上限。2026-12-20)
            setups = int(setups) + int(sc.get("add") or 0)
            if sc.get("min"):
                setups = max(setups, int(sc["min"]))
            if sc.get("max"):
                setups = min(setups, int(sc["max"]))
        if setups:
            if pm == "lathe+mill":
                lathe_n = f.get("setups_lathe") or int(sc.get("lathe_default") or 2)
                mill_n = max(setups - lathe_n, 1)
                add("lot", "段取り(旋盤)", pl["setup_lathe"] * lathe_n, "LATHE", count=lathe_n, unit=pl["setup_lathe"], rule="setup_lathe")
                add("lot", "段取り(フライス)", pl["setup_mill"] * mill_n, "MACHINING", count=mill_n, unit=pl["setup_mill"], rule="setup_mill")
            else:
                key = {"lathe": "setup_lathe", "resin": "setup_resin"}.get(pm, "setup_mill")
                add("lot", "段取り", pl[key] * setups, main, count=setups, unit=pl[key], rule=key)
        if f.get("grind_faces") or f.get("grind_cyl_count"):
            add("lot", "段取り(研削)", pl["setup_grind"], "GRIND", rule="setup_grind")
        if f.get("inspection_report"):
            add("lot", "検査表作成", pl["inspection_report"], "INSPECTION", rule="inspection_report")

        # ---- 1個あたり ----
        if pm == "sheet_cut":
            add("part", "切り出し", pp["cut_piece"], "CUT", sf)
        elif pm == "assembly":
            for h in f.get("holes", []) or []:
                n = int(h.get("count") or 1)
                add("part", "組立後の穴あけ", n * pp["drill_each"], "ASSEMBLY", count=n, unit=pp["drill_each"])
        else:
            from . import stock
            for nm, st_m, ct_m, n in stock.cutting(self, rec):       # 材料表の 段取り・切断の分(2026-12-25)
                add("lot", "材料取りの段取り", st_m, "CUT", 1.0, detail=nm)
                add("part", "材料の切断", ct_m * n, "CUT", 1.0, detail=nm, count=n, unit=ct_m)
            is_lathe = pm in ("lathe", "lathe+mill") or (pm == "resin" and bool(dims0.get("diameter_mm")))
            add("part", "基本(材取り・測定・バリ取り)", pp["base_lathe"] if is_lathe else pp["base"], main, sf, rule="base_lathe" if is_lathe else "base")
            dims = rec.get("dimensions", {})
            if pm in ("lathe", "lathe+mill") or (dims.get("diameter_mm") and pm == "resin" and dims.get("length_mm")):
                D, L = dims.get("diameter_mm") or 0, dims.get("length_mm") or 0
                vol = math.pi / 4 * D * D * L / 1000.0
                if pm0 == "cut_weld":                # 組んだ後の外形ではなく、丸い素材それぞれの体積
                    from .multi import parts, round_volume_cm3
                    vol = round_volume_cm3(rec) if parts(rec) else vol
                raw = pm0 != "cut_weld" and stock.as_is(self, rec)       # 長い軸: みがき棒の外径をそのまま使う → 端面だけ(2026-12-25 ユーザー指示)
                add("part", "外径・端面加工", pp["turn_base"] + (0 if raw else vol * pp["turn_per_cm3"]), "LATHE" if pm != "resin" else "RESIN", mf,
                    extra={"as_is": "外径はみがき棒のまま(端面だけ)"} if raw else None)
            else:
                faces = f.get("faces_to_machine")
                if faces is None:
                    faces = {"HOT_6F": 0, "COLD_6F": 0, "PRECISION_CUT_6F": 0, "GRIND_6G": 0, "GRIND_4F2G": 0,
                             "GRIND_4F2RG": 0, "HOT_2F": 4, "COLD_2F": 4, "HOT_4F": 2, "COLD_4F": 2,
                             "SHEET_AS_IS": 0}.get(rec.get("material", {}).get("supply_code"), 6)
                area = self.surface_dm2(rec) or 0
                pr = T.get("plate_rule") or {}
                s3 = sorted(dims0.get("finished_sizes") or [])
                if (pr and f.get("faces_to_machine") is None and len(s3) == 3
                        and (s3[0] <= pr["max_thickness_mm"] or (pr.get("std_thickness") and self._std_thick(s3[0])))
                        and rec.get("material", {}).get("supply_code") not in ("HOT_6F", "COLD_6F", "PRECISION_CUT_6F", "GRIND_6G")):
                    # 板物(r10 ユーザー指摘「板状・L型のシンプルな形状は安い」): 厚みは板のまま。削るのは外周だけ → 面積ではなく外周の長さで
                    peri = 2 * (s3[1] + s3[2])
                    add("part", "外周加工(板物)", peri / 100 * pr["contour_per_100mm"] + pr.get("contour_base", 0), main, mf0)
                    faces = 0
                if faces:
                    add("part", f"外形面加工({faces}面)", faces / 6 * area * pp["face_mill_per_dm2"] + faces * pp["face_mill_per_face"],
                        main, mf, count=faces)
            mill_rate = "MACHINING" if pm == "lathe+mill" else main
            for key, ukey, label in PART_FEATURES:
                n = f.get(key) or 0
                if n and key in VOLUME_FEATURES and self._volume_cut(rec, f, key, n, label, pp, mill_rate, mf, add, reasons):
                    continue                               # 重切削・軽切削は削る体積から分を出す(2026-12-20 ユーザー指示)
                if n:
                    lathe_keys = ("groove_count", "thread_cut_count", "taper_count", "knurl_count", "step_count")
                    rate = ("LATHE" if pm.startswith("lathe") else main) if key in lathe_keys and is_lathe else mill_rate
                    u = pp["step_lathe_each"] if (key == "step_count" and is_lathe) else pp[ukey]
                    add("part", label, n * u, rate, mf, count=n, unit=u, rule="step_lathe_each" if (key == "step_count" and is_lathe) else ukey)
            sh = T.get("small_holes") or {}
            for h in f.get("holes", []) or []:
                k = h.get("kind", "other")
                n = int(h.get("count") or 1)
                d, dep = _fnum(h.get("dia_mm")), _fnum(h.get("depth_mm"))
                tier = _drill_tier(d, sh) if k in DRILL_KINDS else None
                if tier:                                   # φ1.0未満のキリ穴(2026-10-29)
                    add("lot", f"細穴キリの工具費 φ{_fmt(d)}", tier["tool"], mill_rate, 1.0)
                    add("part", f"細穴キリ φ{_fmt(d)}", n * tier["each"], mill_rate, count=n, unit=tier["each"])
                else:
                    hu = HOLE_UNIT.get(k, "drill_each")
                    if hu == "reamer_each" and d is not None and d > BORE_MM and "bore_each" in base_ov:
                        hu = "bore_each"                      # 太い精密穴はリーマではなく中ぐり(2026-12-26)。分を決めていない時はリーマと同じ
                    det = " ".join(x for x in ("" if h.get("thread") else (f"φ{_fmt(d)}" if d is not None else ""),
                                               f"深さ{_fmt(dep)}" if dep is not None else (str(h.get("depth") or "") if h.get("depth") else ""),
                                               f"×{n}") if x)
                    add("part", f"{HOLE_LABEL.get(k, '穴')}{' ' + h['thread'] if h.get('thread') else ''}",
                        n * pp[hu], mill_rate, mf, count=n, unit=pp[hu], detail=det, rule=hu)
                _deep_hole(d, dep, n, sh, add, reasons, mill_rate)
            geo = f.get("geometric_tolerances", []) or []
            if geo:
                ultra = sum(1 for g in geo if (g.get("value_mm") or 1) <= 0.01)
                gm = len(geo) * pp["geo_tol_each"] + ultra * pp["geo_tol_ultra_extra"]
                cap = float(pp.get("geo_tol_max") or 0)       # 何か所あっても、測るのは1回のつかみでまとめて(上限。2026-12-26)
                if cap and gm > cap:
                    add("part", "幾何公差", cap, mill_rate, sf, detail=f"{len(geo)}か所・上限", rule="geo_tol_max")
                else:
                    add("part", "幾何公差", gm, mill_rate, sf, count=len(geo), unit=pp["geo_tol_each"], rule="geo_tol_each")
            gf = f.get("grind_faces") or 0
            if gf:
                s = sorted(dims.get("finished_sizes") or [0, 0, 0])
                face_dm2 = (s[1] * s[2]) / 1e4 if len(s) == 3 else 0.1
                add("part", f"平面研削({gf}面)", gf * (pp["grind_face_base"] + face_dm2 * pp["grind_face_per_dm2"]), "GRIND", mf, count=gf)
            gc = f.get("grind_cyl_count") or 0
            if gc:
                add("part", "円筒研削", gc * pp["grind_cyl_each"], "GRIND", mf, count=gc, unit=pp["grind_cyl_each"], rule="grind_cyl_each")
            drill_dias = {_fnum(h.get("dia_mm")) for h in f.get("holes", []) or [] if h.get("kind", "other") in DRILL_KINDS}
            fhl = f.get("fine_holes") or []
            # 2026-12-22: 径の無い「細穴」(数だけ)は放電にしない(中身はリーマ・H7 の精密穴の数で、holes にもう入っていた。1穴60分が二重に付いていた)
            if isinstance(fhl, (int, float)) and not isinstance(fhl, bool):
                fhl = [{"count": int(fhl)}] if fhl > 0 else []
            fhl = [x for x in fhl if isinstance(x, dict)] if isinstance(fhl, list) else []
            nodia = sum(int(x.get("count") or 1) for x in fhl if _fnum(x.get("dia_mm")) is None)
            fine = sum(int(h.get("count") or 1) for h in f.get("holes", []) or [] if h.get("kind") in ("reamer", "pin"))
            if nodia > fine:
                reasons.append(f"細穴(fine_holes)に径が無い({nodia}か所)→ 計算に入れていません(φ0.5以下の穴があれば径・深さを入れる)")
            fhl = [x for x in fhl if _fnum(x.get("dia_mm")) is not None]
            for fh in (fhl if isinstance(fhl, list) else []):
                if not isinstance(fh, dict):
                    continue
                n = int(fh.get("count") or 1)
                d, dep = _fnum(fh.get("dia_mm")), _fnum(fh.get("depth_mm"))
                if d is not None and d in drill_dias:      # AI が同じ穴を holes と fine_holes の両方に書いた → 1回だけ
                    reasons.append(f"φ{_fmt(d)} の穴が holes と fine_holes の両方にある → holes の方だけで計算")
                    continue
                if _is_edm(d, dep, sh):
                    add("part", ("細穴放電" + (f" φ{_fmt(d)}" if d is not None else "")), n * pp["fine_hole_edm_each"], "EDM", count=n, unit=pp["fine_hole_edm_each"])
                else:                                      # φ0.5超、または5D未満 → キリ(2026-10-29)
                    tier = _drill_tier(d, sh)
                    if tier:
                        add("lot", f"細穴キリの工具費 φ{_fmt(d)}", tier["tool"], mill_rate, 1.0)
                        add("part", f"細穴キリ φ{_fmt(d)}", n * tier["each"], mill_rate, count=n, unit=tier["each"])
                    else:
                        add("part", f"キリ穴 φ{_fmt(d)}", n * pp["drill_each"], mill_rate, mf, count=n, unit=pp["drill_each"], rule="drill_each")
                _deep_hole(d, dep, n, sh, add, reasons, mill_rate)
            wl = f.get("wire_cut_length_mm") or 0
            if wl:
                add("part", "ワイヤーカット", wl / 10 * pp["wire_cut_per_10mm"], "WEDM", mf)
        am = f.get("assembly_minutes") or 0
        if am:
            add("part", "組立・接着", am, "ASSEMBLY")
        if f.get("clean_pack"):
            add("part", "脱脂洗浄・クリーン梱包", pp["clean_pack"], "DEBURR")
        ul = self.rules.get("urethane_lining") or {}
        sraw = str(_g(rec, "surface", "raw") or "")
        if ul and (_g(rec, "surface", "code") == "URETHANE_LINING" or any(k in sraw for k in ul.get("keywords") or [])):
            dm = rec.get("dimensions") or {}           # ウレタンライニング: t10×100×100 以内は一律60分、超えたら体積に比例(2026-11-06)
            fs = [x for x in (dm.get("finished_sizes") or []) if isinstance(x, (int, float))]
            if dm.get("diameter_mm") and dm.get("length_mm"):
                vol = float(dm["diameter_mm"]) ** 2 * float(dm["length_mm"])
            elif len(fs) == 3:
                vol = fs[0] * fs[1] * fs[2]
            else:
                vol = 0
            base = float(ul.get("base_volume_mm3") or 100000)
            k = max(1.0, vol / base) if vol else 1.0
            if ul.get("setup_minutes"):            # 段取り(ロットごと)= 数量が増えると1個あたりが安くなる
                add("lot", "ウレタンライニング段取り", float(ul["setup_minutes"]), ul.get("rate") or "LINING", 1.0, detail="ロットごと")
            add("part", "ウレタンライニング", float(ul.get("minutes") or 60) * k, ul.get("rate") or "LINING", 1.0,
                detail=("t10×100×100以内(一律)" if k <= 1 else f"体積 {vol/base:.2f}倍(t10×100×100比)"))
        if pm0 == "cut_weld":
            wl, wn = float(_fnum(f.get("weld_length_mm")) or 0), int(_fnum(f.get("weld_count")) or 0)
            if not (wl or wn):
                reasons.append("切削溶接なのに溶接量(features.weld_length_mm か weld_count)が未入力 → 2か所で計算")
                wn = 2
            add("lot", "溶接段取り", pl["setup_weld"], "WELD")
            if wl:
                add("part", f"溶接({wl:.0f}mm)", wl / 10 * pp["weld_per_10mm"], "WELD", sf)
            else:
                add("part", "溶接", wn * pp["weld_each"], "WELD", sf, count=wn, unit=pp["weld_each"])
            pm = pm0
        add("part", "検査", pp["inspection"], "INSPECTION", sf, rule="inspection")

        lot_yen = sum(i["minutes"] * rates[i["rate"]] / 60 for i in items if i["kind"] == "lot")
        part_yen = sum(i["minutes"] * rates[i["rate"]] / 60 for i in items if i["kind"] == "part")
        for i in items:
            i["yen"] = round(i["minutes"] * rates[i["rate"]] / 60)
        return {
            "process_main": pm, "material_time_factor": mf0, "size_factor": sf, "items": items,
            "lot_minutes": round(sum(i["minutes"] for i in items if i["kind"] == "lot"), 1),
            "part_minutes": round(sum(i["minutes"] for i in items if i["kind"] == "part"), 1),
            "lot_yen": round(lot_yen), "part_yen": round(part_yen),
            "yen_per_piece": round(part_yen + lot_yen / qty),
        }

    # ------------------------------------------------------------------ 外注
    @staticmethod
    def max_len_mm(rec: dict) -> Optional[float]:
        """部品の最大寸法(mm)。丸物は 外径・長さ、角物は 3辺の最大。"""
        d = rec.get("dimensions") or {}
        vals = [d.get("diameter_mm"), d.get("length_mm")] + list(d.get("finished_sizes") or [])
        vals = [float(v) for v in vals if v]
        return max(vals) if vals else None

    def outsourcing(self, rec: dict, qty: int, reasons: list[str]) -> dict:
        O = self.rules["outsourcing"]
        lines: list[dict] = []
        wg = self.finished_weight_g(rec) or 0
        area = self.surface_dm2(rec) or 0
        for group, code in (("heat", _g(rec, "heat_treatment", "code")), ("surface", _g(rec, "surface", "code"))):
            if not code or code == "NONE":
                continue
            r = O[group].get(code, "missing")
            if r == "missing":
                reasons.append(f"外注単価が無い{'熱処理' if group == 'heat' else '表面処理'}: {code}")
                continue
            if r is None:
                continue
            amount = {"per_kg": wg / 1000 * qty, "per_dm2": area * qty, "per_piece": qty}[r["basis"]]
            yen = max(r["min_lot"], amount * r["rate"])
            line = {"group": group, "code": code, "label": r["label"], "basis": r["basis"],
                    "amount": round(amount, 3), "rate": r["rate"], "min_lot": r["min_lot"],
                    "lot_yen": round(yen), "shipping": O["shipping_per_vendor_lot"]}
            small = O.get(f"{group}_small_part")       # 小物は図面ごとの最低料金を使わない(熱処理 r4、表面処理 r10)
            L = self.max_len_mm(rec)
            if small and L and L <= small["max_len_mm"]:
                per_piece = next(y for mx, y in small["per_piece_by_size"] if L <= mx)
                line.update(min_lot=0, per_piece_min=per_piece, lot_yen=round(max(amount * r["rate"], per_piece * qty)),
                            shipping=small.get("shipping", 0), basis_note=f"小物(最大{L:g}mm): {per_piece}円/個〜")
            lines.append(line)
        for x in rec.get("outsource_extra", []) or []:   # 図面ごとの追加外注(例: ばね手配)
            lines.append({"group": "extra", "code": x.get("code"), "label": x.get("label"), "lot_yen": x.get("lot_yen", 0),
                          "shipping": x.get("shipping", 0)})
        lot = sum(l["lot_yen"] + (l.get("shipping") or 0) for l in lines)
        return {"lines": lines, "lot_yen": round(lot), "yen_per_piece": round(lot / qty)}

    # ------------------------------------------------------------------ 合計
    def corrections(self, rec: dict) -> dict:
        c = self.corr or {}
        cust = _g(rec, "header", "customer")
        try:                                      # 客先の表記ゆれをそろえた名前でも補正値を引く(2026-11-11)
            from .customers import canonical, short
            bc = c.get("by_customer") or {}
            for k in (canonical(cust), short(canonical(cust)), short(cust)):   # 一覧に出る短い名前で補正値を入れた時も効く
                if cust in bc:
                    break
                if k in bc:
                    cust = k
        except Exception:  # noqa: BLE001
            pass
        return {
            "global": float(c.get("global", 1.0) or 1.0),
            "customer": float((c.get("by_customer") or {}).get(cust, 1.0)),
            "process": float((c.get("by_process") or {}).get(rec.get("process_main"), 1.0)),
            "material": float((c.get("by_material") or {}).get(_g(rec, "material", "grade"), 1.0)),
            # D(2026-10-30): 材料費の補正 = 材料費×倍率 + 定額(円/個)、最低額で下支え。小さい材料は少し高く・大きい材料は少し安く
            "material_fixed": float((c.get("by_material_fixed") or {}).get(_g(rec, "material", "grade"), 0) or 0),
            "material_min": float((c.get("by_material_min") or {}).get(_g(rec, "material", "grade"), 0) or 0),
            "drawing": float(_g(rec, "adjust", "drawing_factor", default=1.0)),
            "size": self._dia_factor(rec), "price": 1.0,
        }

    def _dia_factor(self, rec: dict) -> float:
        """太い丸物の加工費の倍率(2026-12-26)。by_dia = {"24": 1.6, "40": 1.8} … φ24以上は 1.6倍、φ40以上は 1.8倍。当てはまる中で一番太い区切りだけ"""
        d = (rec.get("dimensions") or {}).get("diameter_mm")
        if not d or not str(rec.get("process_main") or "").startswith("lathe"):
            return 1.0
        hit = [(float(k), float(v)) for k, v in ((self.corr or {}).get("by_dia") or {}).items() if v and float(k) <= float(d) + 1e-6]
        if not hit or 0 < float((rec.get("dimensions") or {}).get("length_mm") or 0) <= RING_MM:
            return 1.0                                       # 薄い輪・座金は、太くても削る量が少ない
        from . import stock
        return 1.0 if stock.as_is(self, rec) else max(hit)[1]          # 外径がみがき棒のまま(端面だけ)なら、太くても手間は増えない

    def _price_factor(self, price: float) -> float:
        """単価の大きさごとの加工費の倍率(2026-12-26)。by_price = {"1500": 1.0, "3000": 1.4} … 間の単価は間の倍率(なめらかに)。両端より外は端の値"""
        pts = sorted((float(k), float(v)) for k, v in ((self.corr or {}).get("by_price") or {}).items() if v and float(k) > 0)
        if not pts or price <= 0:
            return 1.0
        if price <= pts[0][0]:
            return pts[0][1]
        for (a, x), (b, y) in zip(pts, pts[1:]):
            if price <= b:
                return x + (y - x) * math.log(price / a) / math.log(b / a)
        return pts[-1][1]

    def unit_price(self, rec: dict, qty: int, main: bool = True) -> dict:
        """1個の原価・売価。分類ごとの値・部分見積もり・社内/外注・売価からの割り振りがある図面は partial.py(2026-12-25)"""
        from . import partial
        return partial.compute(self, rec, qty, main) if partial.active(self, rec) else self._unit_full(rec, qty)

    def _unit_full(self, rec: dict, qty: int, buy: bool = True) -> dict:
        reasons: list[str] = []
        from . import multi                              # 材料が2つ以上の図面(2026-12-24): 材料費は全部の材料の合計
        mm = multi.cost(self, rec, reasons, qty)
        mat = mm or self.material_cost(rec, reasons)
        mat_ov = _g(rec, "adjust", "material_yen")
        mq_all = None if mm else material_quote_price(rec)
        src = _g(rec, "adjust", "material_source")      # "calc" = 解析結果を使う(一括修正で選ぶ)。無し = 材料屋の見積があればそれ(2026-10-29)
        calc_yen = mat.get("yen_per_piece")
        from . import stock
        st = None if mm or src or _g(rec, "adjust", "material_supplier") else stock.material(self, rec, qty)
        off = bool((getattr(self, "stock", None) or {}).get("no_suppliers"))
        if src == "quote" and mq_all:              # 一覧の「白」アイコンで白銅に切り替えた(人の値より優先。人の値は消さずに残す)
            mat = {**mat, "calc_yen_per_piece": calc_yen, "yen_per_piece": mq_all["yen"], "quoted": mq_all, "source": mq_all["supplier_label"],
                   "forced": True, "human_yen": round(float(mat_ov)) if mat_ov not in (None, "") else None}
            if mq_all.get("delivery_note"):
                reasons.append(f"材料({mq_all['supplier_label']}): {mq_all['delivery_note']}")
        elif mat_ov not in (None, "") and not (mm and src == "quote"):                  # 人が入れた材料費が最優先
            mat = {**mat, "calc_yen_per_piece": calc_yen, "yen_per_piece": round(float(mat_ov)), "override": True, "source": "人"}
        elif st:                                   # 在庫の丸棒(設定 → 旋盤・材料在庫。補正なし。2026-12-25 ユーザー指示)
            mat = {**mat, "calc_yen_per_piece": calc_yen, "yen_per_piece": st["yen"], "stock": st, "source": "在庫", "stock_dims_mm": [st["dia"], st["len"]], "stock_kg": st["kg"], "stock_shape": "round"}
        elif mq_all and src != "calc" and not (off and mq_all["supplier"] in ("hakudo", "shinx")):             # 材料屋の見積(【4】見積もり確定 の回答)の単価をそのまま材料費に(補正なし)
            mat = {**mat, "calc_yen_per_piece": calc_yen, "yen_per_piece": mq_all["yen"], "quoted": mq_all, "source": mq_all["supplier_label"]}
            if mq_all.get("delivery_note"):
                reasons.append(f"材料({mq_all['supplier_label']}): {mq_all['delivery_note']}")
        else:
            mat = {**mat, "calc_yen_per_piece": calc_yen, "source": "解析"}
        if mq_all:
            mat["quote_available"] = mq_all
        # 原価タブの「どこから反映させたものか」(2026-10-30): 白銅一括(見積もり確定)/白銅単品(材料候補のWeb見積)/ユーザー入力/解析結果
        mat["source_label"] = ("ユーザー入力" if mat.get("override") else (mat["quoted"].get("label") or mat["source"]) if mat.get("quoted") else mat["stock"]["label"] if mat.get("stock") else "解析結果")
        if mm and not mat.get("override"):
            mat.update(source=mm["source"], source_label=mm["source_label"])
        mat["quote_options"] = opts_all = material_quote_options(rec)
        auto = multi.auto(rec) if mm else auto_quote(rec, opts_all)
        used = [] if mat.get("override") else mm["used"] if mm else [mat["quoted"]["supplier"]] if mat.get("quoted") else []
        mat["used"] = used                                # 材料費に使っている材料屋と、それが人の選びか(一覧の色。自動と同じ物を選んだ時は自動の色。2026-12-24 ユーザー指示)
        mat["picked"] = "人" if used and src == "quote" and (mat.get("human_yen") is not None or used != ((auto or []) if mm else [auto["supplier"]] if auto else [])) else "自動"
        mach = self.machining(rec, qty, reasons)
        mins = _g(rec, "adjust", "minutes") or {}
        extra = [x for x in (_g(rec, "adjust", "extra_items") or []) if x.get("minutes") not in (None, "")]
        if mins or extra:
            items = []
            for i in mach["items"]:
                k = i.get("key") or f"{i['kind']}:{i['name']}"
                if k not in mins and i.get("key"):
                    k = f"{i['kind']}:{i['name']}"     # 前の手入力(名前だけのキー)も効かせる
                if k in mins and mins[k] not in (None, ""):
                    i = {**i, "calc_minutes": i["minutes"], "minutes": float(mins[k]), "override": True}
                items.append(i)
            for x in extra:                        # 画面で足した工程(読み取りに無い工程を人が足す。分はそのまま使う)
                rate = x.get("rate") if x.get("rate") in self.rules["charge_rates"] else self.rules["main_rate"].get(rec.get("process_main"), "MACHINING")
                items.append({"kind": "lot" if x.get("kind") == "lot" else "part", "name": f"{x.get('name') or '追加工程'}(追加)",
                              "count": None, "unit_min": None, "minutes": float(x["minutes"]), "rate": rate, "factor": 1.0, "added": True})
            mach = self._totals(items, self.rules["charge_rates"], mach["process_main"], mach["material_time_factor"],
                                mach["size_factor"], qty)
        outs = self.outsourcing(rec, qty, reasons)
        out_ov = _g(rec, "adjust", "outsourcing_yen")    # 一覧で入れた処理費(円/個)。この図面だけ(ユーザー 2026-10-23)
        if out_ov not in (None, ""):
            outs = {**outs, "calc_yen_per_piece": outs["yen_per_piece"], "yen_per_piece": round(float(out_ov)), "override": True}
        mat_yen = mat.get("yen_per_piece")
        sub_v = _g(rec, "adjust", "subcontract_yen")      # 外注費(円/個): 人が入れた時だけ。解析からは求めない(ユーザー 2026-10-24。テックスの「外注費単価」)
        sub = float(sub_v) if sub_v not in (None, "") else 0.0
        corr = self.corrections(rec)
        # r10.1(ユーザー 2026-10-22「原価計算がキモ。補正は原価に掛けて。板金の補正は加工工程の円に」):
        #   原価 = 材料費×材質補正 + 加工費×工程補正×全体補正×図面補正 + 外注費 / 売価 = 原価×販売係数×客先補正
        k_mach = corr["process"] * corr["global"] * corr["drawing"] * corr["size"]
        k_mat = 1.0 if mat.get("quoted") or mat.get("stock") or (mm and not mat.get("override")) else corr["material"]      # 材料屋の見積は補正を掛けない
        use_corr = mat_yen is not None and not mm and not mat.get("quoted") and not mat.get("stock") and not mat.get("override")   # 定額・最低額は解析の計算値の時だけ(人の値・見積はそのまま)
        f_mat = corr["material_fixed"] if use_corr else 0.0
        m_mat = corr["material_min"] if use_corr else 0.0
        mat_corr = max((mat_yen or 0) * k_mat + f_mat, m_mat) if mat_yen is not None else 0
        mach_yen = mach["yen_per_piece"]
        if (self.corr or {}).get("by_price"):               # 倍率を掛ける前の単価(材料+加工。処理・外注は入れない)で決める
            corr["price"] = round(self._price_factor((mat_corr + mach_yen * k_mach) / (1 - float((self.corr or {}).get("margin_rate") or 0))), 4)
            k_mach *= corr["price"]
        cost_plain = (mat_yen or 0) + mach_yen + outs["yen_per_piece"] + sub
        cost = mat_corr + mach_yen * k_mach + outs["yen_per_piece"] + sub
        mach = {**mach, "calc_yen_per_piece": mach_yen, "correction": round(k_mach, 4), "yen_per_piece": round(mach_yen * k_mach)}
        mo = _g(rec, "adjust", "machining_override")      # 加工の上書き(円/個。原価ページ・一覧で人が入れた値)。解析ページの値は変えない(ユーザー 2026-10-25)
        if mo not in (None, ""):
            cost = cost - mach_yen * k_mach + float(mo)
            cost_plain = cost_plain - mach_yen + float(mo)
            mach = {**mach, "analysis_yen_per_piece": mach["yen_per_piece"], "yen_per_piece": round(float(mo)), "override": True}
        if mat_yen is not None and round(mat_corr) != round(mat_yen):
            mat = {**mat, "before_correction": mat_yen, "correction": k_mat, "correction_fixed": f_mat, "correction_min": m_mat,
                   "yen_per_piece": round(mat_corr)}
        # 仕入れ見積もり(2026-12-11 ユーザー指示「見積もり原価=仕入れ見積もり」): 同じ図番の見積があれば、
        #   原価 = 仕入れ値(外注費) + 見積に含まれない分(材料・加工・熱処理・表面処理のうち、その仕入先が含まない物はアプリの計算)
        #   一番安くなる見積を自動で選ぶ。人が選んだ見積があればそれ。外注費を人が入れた時・「使わない」にした時は使わない
        bq = self._buy_quote(rec, qty, mat, mach, outs, sub_v) if buy else {"applied": False, "candidates": [], "why": "分類ごとの値・部分見積もりを使っているので、仕入れ見積は使っていません"}
        if bq.get("applied"):
            sel, inc = bq["selected"], bq["selected"]["scope"]
            if inc.get("material") and mat.get("yen_per_piece") is not None:
                mat = {**mat, "buy_included": True, "before_buy_yen": mat.get("yen_per_piece"), "yen_per_piece": 0}
            if inc.get("machining"):
                mach = {**mach, "buy_included": True, "before_buy_yen": mach["yen_per_piece"], "yen_per_piece": 0}
            if inc.get("heat") or inc.get("surface"):
                keep = [l for l in outs["lines"] if not ((l.get("group") == "heat" and inc.get("heat")) or (l.get("group") == "surface" and inc.get("surface")))]
                lot = sum(l["lot_yen"] + (l.get("shipping") or 0) for l in keep)
                outs = {**outs, "buy_included": [l.get("label") for l in outs["lines"] if l not in keep], "before_buy_yen": outs["yen_per_piece"],
                        "lines": keep, "lot_yen": round(lot), "yen_per_piece": round(lot / qty)}
            sub = float(sel["unit_price"])
            cost = (mat.get("yen_per_piece") or 0) + mach["yen_per_piece"] + outs["yen_per_piece"] + sub
            cost_plain = cost
            reasons.append(f"原価は仕入れ見積もり: {sel['supplier']} {sel.get('date') or ''} {sel['unit_price']:,}円/個"
                           f"({sel['scope_label']}{'' if sel.get('scope_sure') else '・含む範囲は要確認'})")
        # 売価(ユーザー 2026-10-22「売価は一律で2割・4割を乗せる。2割なら 原価÷0.8」): corrections.yaml の margin_rate(粗利率)
        m = (self.corr or {}).get("margin_rate")
        margin = float(m) if m not in (None, "") and 0 <= float(m) < 0.95 else None
        factor = (1 / (1 - margin) if margin is not None else self.rules["sell_factor"]) * corr["customer"]
        raw = cost * factor
        price = round_price(raw, self.rules["rounding"])
        override = _g(rec, "adjust", "override_unit_price")
        if override:
            price = int(override)
        return {"qty": qty, "material": mat, "machining": mach, "outsourcing": outs, "buy_quote": bq,
                "subcontract": {"yen_per_piece": round(sub), "user": sub_v not in (None, ""), "buy": bool(bq.get("applied"))},
                "cost_per_piece": round(cost),
                "cost_plain": round(cost_plain), "sell_factor": round(factor / corr["customer"], 4), "margin_rate": margin, "corrections": corr,
                "cost_corrections": {"machining": round(k_mach, 4), "material": k_mat, "material_fixed": f_mat, "material_min": m_mat}, "sell_corrections": {"customer": corr["customer"]},
                "price_raw": round(raw), "unit_price": price, "amount": price * qty, "override": bool(override), "reasons": reasons,
                "below_cost": price < cost, "material_missing": mat_yen is None and not (bq.get("applied") and bq["selected"]["scope"].get("material"))}

    def _buy_quote(self, rec: dict, qty: int, mat: dict, mach: dict, outs: dict, sub_v) -> dict:
        """仕入れ見積もりの候補と、原価に使う物(2026-12-11)。候補ごとに「仕入れ値 + 含まれない分」を出して一番安い物"""
        try:
            from . import buy_quotes as bqm
            cands = bqm.candidates(_g(rec, "header", "drawing_no"), qty)
        except Exception as ex:  # noqa: BLE001
            return {"applied": False, "candidates": [], "error": str(ex)}
        if not cands:
            return {"applied": False, "candidates": []}
        heat = sum(l["lot_yen"] + (l.get("shipping") or 0) for l in outs["lines"] if l.get("group") == "heat") / qty
        surf = sum(l["lot_yen"] + (l.get("shipping") or 0) for l in outs["lines"] if l.get("group") == "surface") / qty
        other = sum(l["lot_yen"] + (l.get("shipping") or 0) for l in outs["lines"] if l.get("group") not in ("heat", "surface")) / qty
        part = {"material": mat.get("yen_per_piece") or 0, "machining": mach["yen_per_piece"], "heat": heat, "surface": surf}
        for c in cands:
            rest = sum(v for k, v in part.items() if not c["scope"].get(k)) + other
            c["rest_yen"] = round(rest)
            c["effective_yen"] = round(c["unit_price"] + rest)
        cands.sort(key=lambda c: c["effective_yen"])
        pid = rec.get("id") or ""
        pk = bqm.pick_of(pid)
        out = {"candidates": cands, "picked": pk}
        if sub_v not in (None, ""):
            return {**out, "applied": False, "why": "外注費を人が入れているので、その値を使っています"}
        if pk == "off":
            return {**out, "applied": False, "why": "「仕入れ見積を使わない」にしています"}
        sel = next((c for c in cands if c["id"] == pk), None) if pk else None
        by = "人" if sel else "自動(一番安い)"
        sel = sel or next((c for c in cands if not c.get("unsure")), None)
        if not sel:
            return {**out, "applied": False, "why": "【5】をまとめて読んだ見積だけなので、人が確かめるまで原価に使いません"}
        return {**out, "applied": True, "selected": sel, "picked_by": by}

    # ------------------------------------------------------------------ 図面ごとの調整(ユーザー 2026-10-22)
    # adjust.rule_overrides = {"charge_rates": {"MILL": 6000}, "sell_factor": 1.3}  → その図面だけルールを変えて計算
    # adjust.minutes        = {"part:外形・面": 12}                                  → 工程の分数をその図面だけ変える
    # adjust.material_yen   = 1200                                                   → 材料費(円/個)をその図面だけ決める
    # adjust.decided        = {"cost": 800, "unit_price": 1100, "qty": 2, ...}       → 人が決めた原価・売価(計算値とは別に持つ)
    RULE_OVERRIDE_KEYS = ("charge_rates", "sell_factor", "margin_rate", "margin_rate_out")

    def for_record(self, rec: dict) -> "Estimator":
        from . import partial
        ov = partial.overrides(rec)
        if not ov:
            return self
        e = copy.copy(self)
        e._base = getattr(self, "_base", self)      # 図面ごとのルールを入れる前の計算(部分見積もりの「全体の値段」用)
        e.rules = copy.deepcopy(self.rules)
        for k, v in ov.items():
            if k not in self.RULE_OVERRIDE_KEYS or v in (None, "", {}):
                continue
            if k == "margin_rate_out":             # 外注だけの粗利率は partial.py が見る(2026-12-25)
                continue
            if k == "margin_rate":                 # この図面だけの粗利率
                e.corr = {**(self.corr or {}), "margin_rate": float(v)}
                continue
            if isinstance(v, dict):
                e.rules[k] = {**e.rules[k], **{kk: float(vv) for kk, vv in v.items() if vv not in (None, "")}}
            else:
                e.rules[k] = float(v)
        return e

    AI_FILLABLE = ("material.grade", "material.supply_code", "dimensions.finished_sizes", "dimensions.diameter_mm",
                   "dimensions.length_mm", "process_main", "precision_class", "surface.code", "heat_treatment.code", "header.quantity")

    @classmethod
    def with_ai_fills(cls, rec: dict) -> tuple[dict, list[str]]:
        """読めなかった事実(null)だけ、見積もりAIの推定値(ai_estimate.filled_facts)で埋めた写しを返す。事実の欄は変えない。"""
        fills = _g(rec, "ai_estimate", "filled_facts") or {}
        if not fills:
            return rec, []
        r, used = copy.deepcopy(rec), []
        for key, item in fills.items():
            if key not in cls.AI_FILLABLE:
                continue
            val = item.get("value") if isinstance(item, dict) else item
            sec, _, fld = key.rpartition(".")
            box = r.setdefault(sec, {}) if sec else r
            cur = box.get(fld)
            if val in (None, "", []) or cur not in (None, "", []):
                continue
            box[fld] = val
            used.append(f"AI推定で補った: {key} = {val}")
        return r, used

    def precision_stock(self, rec: dict) -> tuple[dict, Optional[str]]:
        """精度の高い部品は、高精度材料(研削6面=サーフェース6F)から加工を始める前提で材料を見る。
        ユーザー指示 2026-10-23「切削後に 0.1 とか精度が入っている部品は高精度材料から。400円は冷間2F くらいの値段」。
        人が仕入区分を訂正していれば(fact_edits)変えない。"""
        rule = (self.rules.get("stock") or {}).get("precision_upgrade") or {}
        m = rec.get("material") or {}
        form = m.get("supply_code")
        if not rule or form not in (rule.get("from") or []):
            return rec, None
        if any(e.get("field") == "supply_code" for e in rec.get("fact_edits") or []):
            return rec, None
        f = rec.get("features") or {}
        hit = rec.get("precision_class") in (rule.get("precision_classes") or []) or (f.get("tight_tolerance_dims") or 0) >= int(rule.get("min_tight_dims") or 99)
        if not hit:
            return rec, None
        r = copy.deepcopy(rec)
        r["material"]["supply_code"] = rule["to"]
        return r, f"精度が高い部品のため材料を {rule['to']}(高精度材料)で計算(図面の読み取りは {form})"

    def estimate(self, rec: dict, qty: Optional[int] = None) -> dict:
        from . import price_lock                   # ロック中の図面(2026-12-22): 図面側が同じなら前の計算結果のまま、直した時はロックした時の全体の値で
        if price_lock.of(rec):
            if not qty and price_lock.frozen(rec):
                return price_lock.kept(rec)
            return price_lock.estimator(self, rec)._estimate_now(rec, qty)
        return price_lock.estimator(self, rec)._estimate_now(rec, qty)

    def _estimate_now(self, rec: dict, qty: Optional[int] = None) -> dict:
        rec, fixed = _clean_features(rec)          # AIが数・文字で書いた一覧の項目を、計算できる形にそろえる(2026-10-29)
        rec, ai_used = self.with_ai_fills(rec)
        if fixed:
            ai_used = list(ai_used) + [f"読み取りの書き方が違う項目を直して計算: {', '.join(fixed)}(読取内容を確認)"]
        gb = guess_blank(rec)
        if gb:                                     # 展開寸法の無い曲げ物・箱物: 塊ではなく板として計算(2026-12-22)
            rec = {**rec, "features": {**(rec.get("features") or {}), "blank_sizes_mm": gb[0]}}
        rec, up = self.precision_stock(rec)
        if gb:
            ai_used = list(ai_used) + [gb[1]]
        if up:
            ai_used = ai_used + [up]
        e = self.for_record(rec)
        out = e._estimate(rec, qty)
        if out.get("status") != "SKIP":
            if ai_used:
                out["reasons"] = list(dict.fromkeys(out["reasons"] + ai_used))
                if out["status"] == "OK" and any(x.startswith("AI推定") for x in ai_used):
                    out["status"] = "NEEDS_REVIEW"
            out["ai_filled"] = [x for x in ai_used if x.startswith("AI推定")]
            out["material"]["upgrade_note"] = next((x for x in ai_used if x.startswith("精度が高い")), None)
            out["rule_overrides"] = _g(rec, "adjust", "rule_overrides") or {}
            dec = _g(rec, "adjust", "decided")
            out["decided"] = dec or None
        return out

    def _estimate(self, rec: dict, qty: Optional[int] = None) -> dict:
        now = datetime.now().isoformat(timespec="seconds")
        if rec.get("quote_target") is False or rec.get("page_kind", "drawing") not in ("drawing", "assembly_drawing"):
            return {"status": "SKIP", "reasons": [rec.get("skip_reason") or f"page_kind={rec.get('page_kind')}"],
                    "rule_version": self.rules["rule_version"], "computed_at": now}
        q = int(qty or _g(rec, "header", "quantity", default=1) or 1)
        from . import partial
        prod = q
        if not qty:
            q = partial.pieces(rec, q)             # 部分見積もり: 台数 × 1台に使う数
        main = self.unit_price(rec, q)
        if not qty and not _g(rec, "header", "quantity"):   # 数量が分からない時に黙って1個で計算しない(ユーザー 2026-10-23)
            main["reasons"] = main["reasons"] + ["数量が図面・部品リストに無いので1個で計算しています(一覧で数量を入れてください)"]
        tiers = {}
        for t in sorted(set(self.rules.get("quantity_tiers", [1]) + [q])):
            u = self.unit_price(rec, t, main=t == q)
            tiers[str(t)] = {"unit_price": u["unit_price"], "cost_per_piece": u["cost_per_piece"]}
        reasons = list(dict.fromkeys(_flat_reasons(main["reasons"]) + _flat_reasons(_g(rec, "quality", "review_reasons", default=[]))))
        status = "NEEDS_INPUT" if main["material_missing"] else ("NEEDS_REVIEW" if reasons else "OK")
        if status == "NEEDS_REVIEW" and _g(rec, "quality", "user_ok"):
            status = "OK"                  # 人が「OK」にした(一括修正)。理由の一覧は残す
        pi = partial.info(self, rec, main, prod)
        return {**main, **({"partial": pi} if pi else {}), "tiers": tiers, "status": status, "reasons": reasons, "calc_rev": CALC_REV,
                "process_label": _process_label(rec),
                "rule_version": self.rules["rule_version"], "computed_at": now}

    # ------------------------------------------------------------------ JSONの派生項目を更新
    def apply(self, rec: dict) -> dict:
        """estimate を計算して rec に書き込む(weights / process_steps / pricing / material_pricing も同期)。"""
        from . import price_lock
        lk = price_lock.of(rec)
        if lk and price_lock.frozen(rec):
            rec["estimate"] = price_lock.kept(rec)
            return rec
        if rec.get("reuse") or (rec.get("extraction") or {}).get("by") == "流用":
            from .reuse import release_price
            release_price(rec)
        est = self.estimate(rec)
        rec["estimate"] = est
        if est["status"] == "SKIP":
            return rec
        if lk:
            if not lk.get("basis"):                # 前の版のロック(時間だけ)
                price_lock.lock(self, rec, lk.get("by") or "人")
            else:
                rec["adjust"]["unit_lock"] = {**lk, "hash": price_lock.input_hash(rec)}
            self = price_lock.estimator(self, rec)
        wf = self.finished_weight_g(rec)
        mat = est["material"]
        if wf and mat.get("stock_kg") and (rec.get("materials") or str(rec.get("process_main") or "").startswith("sheet_")):
            wf = min(wf, mat["stock_kg"] * 1000)       # 溶接品・曲げ物は外形の箱が空洞。仕上がりは素材より重くならない(2026-12-24)
        rec.setdefault("weights", {})
        rec["weights"]["finished_g"] = round(wf, 2) if wf else None
        rec["weights"]["stock_g"] = round(mat["stock_kg"] * 1000, 2) if mat.get("stock_kg") else None
        rec["process_steps"] = self.process_steps(rec)
        rec["material_pricing"] = {**(rec.get("material_pricing") or {}),
                                   "stock_weight_g": rec["weights"]["stock_g"], "base_price_yen_per_kg": mat.get("base_yen_per_kg"),
                                   "k1": mat.get("k1"), "k2": mat.get("k2"), "k3": mat.get("k3"),
                                   "fixed_fees_yen": mat.get("cut_fee"), "price_yen": mat.get("yen_per_piece"),
                                   "status": "OK" if mat.get("yen_per_piece") is not None else "NEEDS_INPUT"}
        rec["pricing"] = {"material_yen": mat.get("yen_per_piece"), "machining_yen": est["machining"]["yen_per_piece"],
                          "plating_yen": est["outsourcing"]["yen_per_piece"], "total_yen": est["unit_price"],
                          "tiers": {k: {"unit": v["unit_price"]} for k, v in est["tiers"].items()}}
        return rec

    def process_steps(self, rec: dict) -> list[dict]:
        """工程1..N(社内TXT準拠: 材料 → 加工 → 熱処理 → メッキ → 送料 → 検査)。"""
        pm = rec.get("process_main")
        f = rec.get("features", {}) or {}
        steps = ["材料"]
        weld = pm == "cut_weld"
        pm = cut_weld_base(rec) if weld else pm
        steps += {"lathe+mill": ["旋盤", "フライス"], "lathe": ["旋盤"], "mill": ["フライス"], "machining5": ["マシニング"],
                  "resin": ["樹脂切削"], "sheet_cut": ["切断"], "assembly": ["組立"], "grind": ["平面研削"],
                  "sheet_flat": ["レーザー切断"], "sheet_bend": ["レーザー切断", "曲げ"],
                  "sheet_weld": ["レーザー切断"] + (["曲げ"] if (f.get("bend_count") or 0) else []) + ["溶接"]}.get(pm, ["その他"])
        if any(h.get("kind") in ("tap",) for h in f.get("holes", []) or []) and pm in ("lathe",):
            steps.append("タップ")
        if weld:
            steps.append("溶接")
        heat = _g(rec, "heat_treatment", "code")
        if heat and heat != "NONE":
            steps.append(self.heat_codes.get(heat, {}).get("label", heat))
        if f.get("grind_faces"):
            steps.append("平面研削")
        if f.get("grind_cyl_count"):
            steps.append("円筒研削")
        sh = (self.rules.get("time") or {}).get("small_holes") or {}
        fh = f.get("fine_holes")
        if fh and (not isinstance(fh, list) or any(not isinstance(x, dict) or _is_edm(_fnum(x.get("dia_mm")), _fnum(x.get("depth_mm")), sh) for x in fh)):
            steps.append("細穴放電")
        surf = _g(rec, "surface", "code")
        if surf and surf not in ("NONE", "DEGREASE"):
            steps.append("メッキ")
        if (heat and heat != "NONE") or (surf and surf not in ("NONE", "DEGREASE")):
            steps.append("送料")
        if f.get("assembly_minutes") and pm != "assembly":
            steps.append("組立")
        steps.append("検査")
        return [{"seq": i + 1, "label": s} for i, s in enumerate(steps)]


# ---- 一覧で持つ特徴(穴・細穴・幾何公差)の書き方のゆれを吸収する(2026-10-29: fine_holes に数が入って再計算が止まった)
_LIST_FEATURES = ("holes", "fine_holes", "geometric_tolerances")


def _as_objs(x) -> tuple[list, bool]:
    """[{...}] の形にそろえる。戻り値: (そろえた一覧, 直したか)"""
    if x is None or x == "" or x == [] or x == 0:
        return [], False
    if isinstance(x, bool):
        return [], True
    if isinstance(x, (int, float)):
        return [{"count": int(x)}], True
    if isinstance(x, dict):
        return [x], True
    if isinstance(x, str):
        return [{"count": 1, "note": x}], True
    out, fixed = [], False
    for v in x if isinstance(x, (list, tuple)) else [x]:
        if isinstance(v, dict):
            out.append(v)
        elif isinstance(v, (list, tuple)):
            sub, _ = _as_objs(list(v))
            out += sub
            fixed = True
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            out.append({"count": 1, "dia_mm": v})
            fixed = True
        elif v not in (None, ""):
            out.append({"count": 1, "note": str(v)})
            fixed = True
    return out, fixed


def _clean_features(rec: dict) -> tuple[dict, list]:
    f = rec.get("features")
    if not isinstance(f, dict):
        return rec, []
    fixed, nf = [], None
    for k in _LIST_FEATURES:
        if k in f:
            v, ch = _as_objs(f[k])
            if ch:
                nf = nf or dict(f)
                nf[k] = v
                fixed.append(k)
    if not fixed:
        return rec, []
    return {**rec, "features": nf}, fixed


# ---- 材料屋の見積(回答)を材料費に使う(2026-10-29) ----------------------------------------------
_SUPPLIER_ORDER = ("hakudo", "shinx", "misumi", "monotaro")
_SUPPLIER_LABEL = {"hakudo": "白銅", "misumi": "ミスミ", "monotaro": "モノタロウ", "shinx": "シンクス"}


def _csv_quote(sup: str, r: dict) -> Optional[dict]:
    up, total, q = r.get("unit_price"), r.get("total"), r.get("qty")
    try:
        if up not in (None, "") and ("員数" in str(r.get("unit_kind") or "員数")):
            yen = float(up)
        elif total not in (None, "") and q:
            yen = float(total) / float(q)
        elif up not in (None, ""):
            yen = float(up)
        else:
            return None
    except (TypeError, ValueError):
        return None
    d = str(r.get("delivery") or "")
    return {"supplier": sup, "supplier_label": _sup_label(sup), "yen": round(yen), "web_no": r.get("web_no"),
            "delivery": d, "delivery_note": "" if (not d or d.isdigit()) else d, "file": r.get("file"), "at": r.get("at"), "source": "CSV"}


def web_quote_for(rec: dict, sup: str) -> Optional[dict]:
    """Web見積(図面詳細の「白銅見積取得」)のうち、今の材料(人の値 > AIの1番目)と同じ条件の結果"""
    from .material_quote import choice
    from .hakudo_web import key
    w = ((rec.get("material_quote_web") or {}).get(sup) or {}).get("items") or {}
    if not w:
        return None
    from .qty_requote import stale               # 数量を変えて取り直している間は、前の数量の値段を「更新中」として使う(2026-12-24)
    conf = w.get(((rec.get("material_quote_web") or {}).get(sup) or {}).get("confirmed") or "")
    if sup in ("hakudo", "shinx") and conf and stale(rec, sup):
        return {**conf, "stale": True}
    if sup == "shinx":                           # シンクス: 最後に取れた条件(2026-12-22)
        return conf
    if sup in ("misumi", "monotaro"):            # 購入品: 今の型番で取れた値(2026-11-02)
        from .purchase import info
        return w.get(f"{info(rec)['model']}|1")
    ch = choice(rec, sup)
    if ch.get("status") != "ok":
        return None
    return w.get(key(ch.get("code"), ch.get("process_code"), ch.get("size"), ch.get("qty")))


def sup_rank(sup: str) -> tuple:
    """材料屋の並び(画面の印・ボタン)。取れた順ではなく、いつも同じ順(2026-12-24 ユーザー指示)。後から増えた材料屋は、この後ろに名前の順"""
    ks = list(_SUPPLIER_ORDER)
    return (ks.index(sup), "") if sup in ks else (len(ks), str(sup))


def material_quote_options(rec: dict) -> list:
    """材料屋ごとの見積(1材料屋につき安い方1つ)。CSVの回答(見積もり確定 = 一括)と Web見積(材料候補 = 単品)の両方があれば安い方
    (2026-10-29「2重で保持して安いほうを反映」。2026-10-30 材料屋が増えても(白銅の次は松本)同じ形で並ぶ)"""
    from . import multi
    from .hakudo_web import per_piece
    if multi.parts(rec):
        return multi.options(rec)
    out = []
    sups = list(dict.fromkeys(list((rec.get("material_quote_result") or {}).keys()) + list((rec.get("material_quote_web") or {}).keys())))
    for sup in sups:
        opts = []
        r = (rec.get("material_quote_result") or {}).get(sup)
        if isinstance(r, dict):
            c = _csv_quote(sup, r)
            if c:
                opts.append(c)
        w = web_quote_for(rec, sup)
        y = per_piece(w) if w else None
        if y is not None:
            opts.append({"supplier": sup, "supplier_label": _sup_label(sup), "yen": round(y), "web_no": w.get("web_no"),
                         "delivery": w.get("delivery") or "", "delivery_note": "", "at": w.get("at"), "source": "Web",
                         "logged_in": w.get("logged_in"), "qty": w.get("qty"), **({"stale": True} if w.get("stale") else {})})
        if opts:
            best = dict(min(opts, key=lambda o: o["yen"]))
            best["others"] = [{"source": o["source"], "yen": o["yen"]} for o in opts if o["source"] != best["source"]]
            best["label"] = best["supplier_label"] + ("一括" if best["source"] == "CSV" else "単品")
            out.append(best)
    return sorted(out, key=lambda o: sup_rank(o["supplier"]))


def material_quote_price(rec: dict, supplier: Optional[str] = None) -> Optional[dict]:
    """材料費に使う材料屋の見積。決めた材料屋(adjust.material_supplier)があればそれ、無ければ自動(auto_quote)"""
    opts = material_quote_options(rec)
    if not opts:
        return None
    want = supplier or ((rec.get("adjust") or {}).get("material_supplier"))
    hit = next((o for o in opts if o["supplier"] == want), None) if want else None
    return hit or auto_quote(rec, opts)


def auto_quote(rec: dict, opts: Optional[list] = None) -> Optional[dict]:
    """自動で選ぶ材料屋: 購入品(ミスミ・モノタロウ)の価格があればそれ(2026-11-11)、無ければ一番安い材料屋(同じ値段なら白銅)。
    シンクスも比べる(2026-12-24 ユーザー指示。前は人が選んだ時だけだった)。寸法・材質を直した後で まだ取り直していないシンクスの値段は、自動では選ばない"""
    opts = material_quote_options(rec) if opts is None else opts
    hit = next((o for o in opts if o["supplier"] in ("misumi", "monotaro")), None)
    if hit:
        return hit
    opts = [o for o in opts if o["supplier"] != "shinx" or _shinx_current(rec)]
    return min(opts, key=lambda o: (o["yen"], o["supplier"] != "hakudo")) if opts else None


def _shinx_current(rec: dict) -> bool:
    """シンクスの値段が、今の材質・寸法(か、人が決めた条件)で取れた物か"""
    from .shinx_auto import cond
    k = str(((rec.get("material_quote_web") or {}).get("shinx") or {}).get("confirmed") or "")
    c = cond(rec, {"qty": 1})
    return bool(c.get("ok")) and (k == c["key"] if c.get("pick") else k.split("|")[:2] == c["key"].split("|")[:2])


def _sup_label(sup: str) -> str:
    try:
        from .material_quote import config
        return (config().get(sup) or {}).get("name") or _SUPPLIER_LABEL.get(sup, sup)
    except Exception:  # noqa: BLE001
        return _SUPPLIER_LABEL.get(sup, sup)
