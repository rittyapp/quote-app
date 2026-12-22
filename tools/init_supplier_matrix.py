"""取引先別の工程分類（能力1/0・価格範囲）を作る。

`取引先情報.xlsx` のFAX番号をキーに、加工能力・材質・価格範囲の
入力用Excelを作る。既存ファイルは --force を付けない限り上書きしない。

初期推定（AI推定・要確認）は market/supplier_defaults.csv に置く。
コードにデータを書かない。ユーザーが直すのは 取引先別工程分類.xlsx。
"""
from __future__ import annotations

import argparse
import csv
import re
from collections import OrderedDict
from pathlib import Path

import openpyxl
import yaml
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

ROOT = Path(__file__).resolve().parents[1]
ADDRESS_BOOK = ROOT / "取引先情報.xlsx"
OUT_DIR = ROOT / "market"
OUT_XLSX = OUT_DIR / "取引先別工程分類.xlsx"
OUT_CSV = OUT_DIR / "suppliers.csv"

CAPABILITIES = [
    ("材料販売", "material_sales"),
    ("フライス", "milling"),
    ("旋盤", "turning"),
    ("研削", "grinding"),
    ("切断", "cutting"),
    ("放電", "edm"),
    ("ワイヤー", "wire"),
    ("溶接", "welding"),
    ("樹脂加工", "resin_cut"),
    ("板金", "sheet_metal"),
    ("プレス", "press"),
    ("組立", "assembly"),
    ("メッキ", "plating"),
    ("アルマイト", "anodizing"),
    ("熱処理", "heat_treatment"),
    ("焼入れ", "hardening"),
    ("塗装", "coating"),
]

MATERIALS = [
    ("アルミ", "aluminum"),
    ("ステンレス", "stainless"),
    ("鋼", "steel"),
    ("銅", "copper"),
    ("樹脂", "resin"),
    ("ゴム", "rubber"),
    ("超硬", "carbide"),
]

SCOPES = [
    ("材料込み", "material_included"),
    ("加工込み", "machining_included"),
    ("表面処理込み", "surface_included"),
    ("熱処理込み", "heat_included"),
    ("全加工込み", "turnkey"),
]

PRICE_RANGE_OPTIONS = [
    "材料+加工(処理なし)",
    "加工のみ(処理なし)",
    "材料のみ",
    "メッキのみ",
    "熱処理のみ",
    "塗装のみ",
    "全加工込み",
    "不明",
]
MAIN_OPTIONS = ["材料商社", "加工屋", "メッキ", "熱処理", "塗装", "ゴム", "樹脂", "商社", "電機・組立", "不明"]
CONF_OPTIONS = ["A", "B", "C"]

DEFAULTS_CSV = OUT_DIR / "supplier_defaults.csv"


def load_defaults() -> dict[str, dict]:
    """AI推定の初期値。正本は 取引先別工程分類.xlsx（ユーザー入力）。"""
    if not DEFAULTS_CSV.exists():
        raise SystemExit(f"{DEFAULTS_CSV} がありません。初期推定なしでは作れません。")
    out: dict[str, dict] = {}
    with DEFAULTS_CSV.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            name = row["name"]
            spec: dict = {
                "main": row["main"] or "不明",
                "price_range": row["price_range"] or "不明",
                "target": int(row["target"] or 1),
                "conf": row["conf"] or "C",
                "note": row["note"] or "",
                "aliases": [a for a in (row["aliases"] or "").split(";") if a],
            }
            for _, key in CAPABILITIES + MATERIALS + SCOPES:
                spec[key] = int(row[key] or 0)
            out[name] = spec
    return out


def sell_factor() -> float:
    path = ROOT / "config" / "estimate_rules.yaml"
    if not path.exists():
        return 1.0
    rules = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return float(rules.get("sell_factor", 1.0))


def norm_fax(value) -> tuple[str, str]:
    text = "" if value is None else str(value).strip()
    inner = text.strip("[]")
    digits = re.sub(r"\D", "", inner)
    if digits and len(digits) >= 9:
        return "tel:" + digits, digits
    alias = inner.upper()
    alias = alias.replace("ー", "-").replace("－", "-")
    return "alias:" + alias, inner


def load_address_book() -> "OrderedDict[str, dict]":
    wb = openpyxl.load_workbook(ADDRESS_BOOK, read_only=True, data_only=True)
    ws = wb["アドレス帳FAX"]
    suppliers: "OrderedDict[str, dict]" = OrderedDict()
    for name, fax in ws.iter_rows(min_row=2, values_only=True):
        if not name:
            continue
        key, raw = norm_fax(fax)
        item = suppliers.setdefault(key, {"key": key, "fax": raw, "names": [], "flags": {}})
        if str(name).strip() not in item["names"]:
            item["names"].append(str(name).strip())
    return suppliers


def classify(item: dict, defaults: dict[str, dict]) -> dict:
    names = item["names"]
    primary = names[0]
    spec = defaults.get(primary)
    if spec is None:
        for name in names:
            if name in defaults:
                spec = defaults[name]
                primary = name
                break
    spec = dict(spec or {})
    spec.setdefault("main", "不明")
    spec.setdefault("price_range", "不明")
    spec.setdefault("target", 1)
    spec.setdefault("conf", "C")
    spec.setdefault("note", "初期推定なし。要確認。")
    spec.setdefault("aliases", [])
    return spec


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="既存のExcelを上書きする")
    args = ap.parse_args()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if OUT_XLSX.exists() and not args.force:
        print(f"既にあります: {OUT_XLSX}（上書きするなら --force）")
        return 0

    suppliers = load_address_book()
    defaults = load_defaults()

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "工程分類"

    headers = ["仕入先ID", "仕入先名", "別名", "FAX", "主区分", "価格範囲", "見積対象", "信頼度"]
    headers += [label for label, _ in CAPABILITIES]
    headers += [label for label, _ in MATERIALS]
    headers += [label for label, _ in SCOPES]
    headers += ["備考"]
    ws.append(headers)

    header_fill = PatternFill("solid", fgColor="1F4E78")
    header_font = Font(color="FFFFFF", bold=True)
    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.freeze_panes = "E2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}1"

    rows = []
    for item in suppliers.values():
        spec = classify(item, defaults)
        aliases = list(item["names"][1:])
        for name in item["names"]:
            for alias in (defaults.get(name) or {}).get("aliases", []):
                if alias not in aliases:
                    aliases.append(alias)
        row = [item["key"], item["names"][0], " / ".join(aliases), item["fax"],
               spec["main"], spec["price_range"], int(spec.get("target", 1)), spec["conf"]]
        for _, key in CAPABILITIES:
            row.append(int(spec.get(key, 0)))
        for _, key in MATERIALS:
            row.append(int(spec.get(key, 0)))
        for _, key in SCOPES:
            row.append(int(spec.get(key, 0)))
        row.append(spec.get("note", ""))
        rows.append(row)
        ws.append(row)

    widths = {"A": 18, "B": 26, "C": 24, "D": 15, "E": 12, "F": 22, "G": 9, "H": 8}
    for col, width in widths.items():
        ws.column_dimensions[col].width = width
    for idx in range(9, len(headers) + 1):
        ws.column_dimensions[get_column_letter(idx)].width = 9
    ws.column_dimensions[get_column_letter(len(headers))].width = 60
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(horizontal="center", vertical="center")
        row[-1].alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

    last = ws.max_row
    dv_10 = DataValidation(type="list", formula1='"1,0"', allow_blank=False, showDropDown=False)
    ws.add_data_validation(dv_10)
    dv_10.add(f"I2:{get_column_letter(len(headers) - 1)}{last}")

    dv_main = DataValidation(type="list", formula1='"' + ",".join(MAIN_OPTIONS) + '"', allow_blank=False)
    ws.add_data_validation(dv_main)
    dv_main.add(f"E2:E{last}")
    dv_scope = DataValidation(type="list", formula1='"' + ",".join(PRICE_RANGE_OPTIONS) + '"', allow_blank=False)
    ws.add_data_validation(dv_scope)
    dv_scope.add(f"F2:F{last}")
    dv_conf = DataValidation(type="list", formula1='"' + ",".join(CONF_OPTIONS) + '"', allow_blank=False)
    ws.add_data_validation(dv_conf)
    dv_conf.add(f"H2:H{last}")

    green = PatternFill("solid", fgColor="E2EFDA")
    gray = PatternFill("solid", fgColor="F2F2F2")
    red = PatternFill("solid", fgColor="FCE4D6")
    for row in ws.iter_rows(min_row=2, min_col=9, max_col=len(headers) - 1):
        for cell in row:
            cell.fill = green if cell.value == 1 else gray
    for row in ws.iter_rows(min_row=2, min_col=7, max_col=7):
        for cell in row:
            cell.fill = green if cell.value == 1 else red

    guide = wb.create_sheet("使い方")
    guide.column_dimensions["A"].width = 22
    guide.column_dimensions["B"].width = 110
    guide_rows = [
        ("このファイル", "取引先ごとの加工能力・材質・価格範囲を入力する正本。1=できる/含む、0=できない/含まない。"),
        ("仕入先ID", "FAX番号または別名。図面ファイル名の接頭辞と照合する。変更しない。"),
        ("主区分", "材料商社／加工屋／メッキ／熱処理／塗装／ゴム／樹脂／商社／電機・組立／不明。"),
        ("価格範囲", "その取引先の見積が何を含むか。材料+加工(処理なし)／加工のみ(処理なし)／材料のみ／メッキのみ／熱処理のみ／塗装のみ／全加工込み／不明。"),
        ("見積対象", "1=基本買値の相場データに使う。メッキ・熱処理・塗装の専業は0（処理費は別枠）。"),
        ("信頼度", "A=見積書で確認、B=社名・業種から推定、C=未確認。Cを優先して埋める。"),
        ("能力フラグ", "フライス、旋盤、溶接、研削、切断、放電、ワイヤー、樹脂加工、板金、プレス、組立、メッキ、アルマイト、熱処理、焼入れ、塗装。"),
        ("材質フラグ", "アルミ、ステンレス、鋼、銅、樹脂、ゴム、超硬。"),
        ("価格フラグ", "材料込み、加工込み、表面処理込み、熱処理込み、全加工込み。"),
        ("処理なしの判定", "表面処理込み=0 かつ 熱処理込み=0 のとき、その見積は「処理なし」として基本相場に入る。"),
        ("使い方", "1) Cの行を中心に1/0を埋める 2) 保存 3) python tools/build_market.py を実行。Excelを直接読む。"),
        ("初期推定", "備考に「要確認」がある行はAIの推定。market/supplier_defaults.csv が元。直すのはこのExcel。"),
        ("注意", "価格範囲とフラグが矛盾する場合はフラグを優先。迷ったら0にして備考へ理由を書く。"),
    ]
    for i, (k, v) in enumerate(guide_rows, 1):
        guide.cell(i, 1, k).font = Font(bold=True)
        guide.cell(i, 2, v).alignment = Alignment(wrap_text=True, vertical="top")

    rules = wb.create_sheet("集計ルール")
    rules.column_dimensions["A"].width = 30
    rules.column_dimensions["B"].width = 100
    rule_rows = [
        ("基本相場", "見積対象=1 かつ 表面処理込み=0 かつ 熱処理込み=0 の明細だけを集計。"),
        ("材料込み", "材料込み=1 の明細を「材料+加工」相場として集計。"),
        ("加工のみ", "材料込み=0 かつ 加工込み=1 の明細を「加工のみ」相場として集計。"),
        ("処理込み", "表面処理込み=1 または 熱処理込み=1 の明細は別表に分離し、基本相場に混ぜない。"),
        ("図面の工程", "見積書・図面のテキストから工程キーワードを抽出し、工程リストを作る。"),
        ("範囲推測", "材質・工程・サイズ・数量が近い明細のP25〜P75を価格範囲とする。"),
        ("見積価格", f"買値中央値×販売係数。係数は config/estimate_rules.yaml の sell_factor（現在 {sell_factor()}）。"),
    ]
    for i, (k, v) in enumerate(rule_rows, 1):
        rules.cell(i, 1, k).font = Font(bold=True)
        rules.cell(i, 2, v).alignment = Alignment(wrap_text=True, vertical="top")

    wb.save(OUT_XLSX)

    with OUT_CSV.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(headers)
        w.writerows(rows)

    from collections import Counter
    conf = Counter(r[7] for r in rows)
    target = Counter(r[6] for r in rows)
    print(f"作成: {OUT_XLSX}")
    print(f"作成: {OUT_CSV}")
    print(f"取引先: {len(rows)}件 / 信頼度 {dict(conf)} / 見積対象 {dict(target)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
