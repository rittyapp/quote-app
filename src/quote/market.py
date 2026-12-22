"""相場データの抽出・集計・照会。

買値入りのFAX見積書をOCRした結果から、材質・工程・サイズ・数量・単価を
取り出し、取引先別工程分類（market/取引先別工程分類.xlsx）と突き合わせる。

価格の約束:
  * 基本相場は「メッキ無し・熱処理無し」の明細だけ。
  * 表面処理・熱処理・塗装は別枠（surface_heat_prices）。
  * 売価は config/estimate_rules.yaml の sell_factor を使う(2026-10-30 時点 1.00。上乗せは補正値で持つ)。
    係数・丸めをコードに書かない。引数 margin を明示した場合だけ従来の markup/gross 計算。
"""
from __future__ import annotations

import csv
import json
import math
import re
import statistics
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = ROOT / "config"
MARKET_DIR = ROOT / "market"

CAPABILITY_COLUMNS = [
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
MATERIAL_COLUMNS = [
    ("アルミ", "aluminum"),
    ("ステンレス", "stainless"),
    ("鋼", "steel"),
    ("銅", "copper"),
    ("樹脂", "resin"),
    ("ゴム", "rubber"),
    ("超硬", "carbide"),
]
SCOPE_COLUMNS = [
    ("材料込み", "material_included"),
    ("加工込み", "machining_included"),
    ("表面処理込み", "surface_included"),
    ("熱処理込み", "heat_included"),
    ("全加工込み", "turnkey"),
]
PROCESS_KEYS = [
    "milling", "turning", "grinding", "cutting", "edm", "wire", "welding",
    "resin_cut", "sheet_metal", "press", "assembly", "plating", "anodizing",
    "heat_treatment", "hardening", "coating",
]
PRIMARY_ORDER = [
    "milling", "turning", "grinding", "cutting", "edm", "wire", "welding",
    "resin_cut", "sheet_metal", "press", "assembly", "plating", "anodizing",
    "heat_treatment", "hardening", "coating",
]
SURFACE_KEYS = {"plating", "anodizing", "coating"}
HEAT_KEYS = {"heat_treatment", "hardening"}
DEFAULT_ROUNDING = [
    {"below": 2000, "unit": 10},
    {"below": 10000, "unit": 50},
    {"below": 100000, "unit": 500},
    {"below": None, "unit": 1000},
]


# ---------------------------------------------------------------- text helpers
def nfkc(s: Any) -> str:
    return unicodedata.normalize("NFKC", "" if s is None else str(s))


def compact(s: Any) -> str:
    t = nfkc(s).upper()
    t = re.sub(r"[\s　\-ー－_/、,，.．:：;；()（）\[\]【】「」『』]", "", t)
    return t


def clean_text(s: Any) -> str:
    return re.sub(r"\s+", " ", nfkc(s)).strip()


def yen(v: Optional[float]) -> str:
    if v is None:
        return "-"
    return f"{int(round(v)):,}円"


def money_value(text: Any) -> Optional[int]:
    """OCRの1トークンから金額を読む。日付・寸法・電話・図番は除外。"""
    t = nfkc(text).strip()
    t = t.replace("¥", "").replace("￥", "")
    t = re.sub(r"\s+", "", t)
    if not t or t in {"-", "—", "円", "円/枚", "円/個"}:
        return None
    if re.search(r"[xX×*]", t):
        return None
    # 「6,798 円/枚」の単位を先に落としてから日付・分数のチェックをする
    t = re.sub(r"\s*円/(枚|個|本|台|組|式|kg|KG)$", "", t)
    t = re.sub(r"\s*円$", "", t)
    if ":" in t or "/" in t:
        return None
    t = re.sub(r"(枚|個|本|台|組|式)$", "", t)
    if not t:
        return None
    m = re.fullmatch(r"0*([0-9][0-9,]*)", t)
    if m:
        raw = m.group(1)
        v = int(raw.replace(",", ""))
        if v <= 0:
            return None
        if len(re.sub(r"\D", "", raw)) >= 9:
            return None
        if 1900 <= v <= 2100 and "," not in raw:
            return None
        return v
    m = re.fullmatch(r"0*([0-9]+)\.([0-9]{3})", t)
    if m:
        # OCRが桁区切りのカンマを点と読んだ場合 (1.250 -> 1250)
        return int(m.group(1) + m.group(2))
    return None


def parse_sizes(text: Any) -> list[float]:
    t = nfkc(text).replace("×", "x").replace("＊", "*").replace("*", "x")
    out: list[float] = []
    for m in re.finditer(r"(?<![0-9.])([0-9]+(?:\.[0-9]+)?)\s*[xX]\s*([0-9]+(?:\.[0-9]+)?)(?:\s*[xX]\s*([0-9]+(?:\.[0-9]+)?))?", t):
        vals = [float(m.group(1)), float(m.group(2))]
        if m.group(3):
            vals.append(float(m.group(3)))
        else:
            # 「15*130 240」のように、寸法の後ろに長さが続く書式
            tail = re.match(r"\s+([0-9]+(?:\.[0-9]+)?)(?![0-9.])", t[m.end():])
            if tail:
                vals.append(float(tail.group(1)))
        vals = [v for v in vals if 0.05 <= v <= 10000]
        if len(vals) >= 2 and not (1900 <= vals[0] <= 2100 and len(vals) == 2):
            out = vals
            break
    if not out:
        # 12*100 100 のような「厚さx巾 長さ」の並び
        m = re.search(r"(?<![0-9.])([0-9]+(?:\.[0-9]+)?)\s*[xX]\s*([0-9]+(?:\.[0-9]+)?)\s+([0-9]+(?:\.[0-9]+)?)(?![0-9.])", t)
        if m:
            vals = [float(m.group(i)) for i in (1, 2, 3)]
            if all(0.05 <= v <= 10000 for v in vals):
                out = vals
    return out


def size_band(sizes: list[float]) -> str:
    if not sizes:
        return "unknown"
    m = max(sizes)
    for limit, label in [(50, "0-50"), (100, "50-100"), (200, "100-200"), (400, "200-400"), (800, "400-800"), (1500, "800-1500")]:
        if m <= limit:
            return label
    return "1500+"


def qty_band(qty: Optional[int]) -> str:
    if not qty or qty <= 0:
        return "unknown"
    if qty == 1:
        return "1"
    if qty <= 4:
        return "2-4"
    if qty <= 9:
        return "5-9"
    if qty <= 49:
        return "10-49"
    if qty <= 99:
        return "50-99"
    return "100+"


# ---------------------------------------------------------------- config
def load_process_config(path: Optional[Path] = None) -> dict:
    path = path or (CONFIG_DIR / "market_processes.yaml")
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


def _pattern(keyword: str) -> re.Pattern:
    k = nfkc(keyword).upper()
    if re.fullmatch(r"[A-Z0-9]{1,4}", k):
        return re.compile(r"(?<![A-Z0-9])" + re.escape(k) + r"(?![A-Z0-9])")
    return re.compile(re.escape(k))


def detect_processes(text: Any, cfg: Optional[dict] = None) -> list[str]:
    cfg = cfg or load_process_config()
    t = nfkc(text).upper()
    found: list[str] = []
    for item in cfg.get("processes", []):
        key = item["key"]
        for kw in item.get("keywords", []):
            if _pattern(kw).search(t):
                found.append(key)
                break
    # SUS3046F のように材質名へ密着した 4F/6F も拾う
    if re.search(r"(?<![A-Z])[246]\s*F(?![A-Z])", t) and "milling" not in found:
        found.append("milling")
    return found


def process_label(key: str, cfg: Optional[dict] = None) -> str:
    cfg = cfg or load_process_config()
    for item in cfg.get("processes", []):
        if item["key"] == key:
            return item["label"]
    return key


def detect_material(text: Any, cfg: Optional[dict] = None) -> tuple[str, str, bool]:
    """(material_key, raw, guess) を返す。見つからなければ ("unknown","",False)。"""
    t = nfkc(text).upper()
    checks = [
        ("stainless", r"SUS\s*[0-9]{2,4}", False),
        ("stainless", r"(?<![A-Z0-9])SUS(?![0-9A-Z])", True),
        ("stainless", r"(?<![A-Z0-9])304(?![0-9])", True),
        ("steel", r"SS\s*400", False),
        ("steel", r"(?<![A-Z0-9])S\s*45C(?![A-Z0-9])", False),
        ("steel", r"(?<![A-Z0-9])S\s*50C(?![A-Z0-9])", False),
        ("steel", r"SCM\s*4[34]0", False),
        ("steel", r"SKD\s*1[16]", False),
        ("steel", r"SKS\s*3", False),
        ("steel", r"SKH\s*[0-9]+", False),
        ("steel", r"(?<![A-Z])SS(?![0-9A-Z])", True),
        ("aluminum", r"A\s*(5052|6061|7075|2017)", False),
        ("aluminum", r"(?<![0-9])(5052|6061|7075|2017)(?![0-9])", False),
        ("aluminum", r"(?<![A-Z0-9])(52S|YH52|YH75|17S)(?![A-Z0-9])", False),   # 白銅のアルミ材名(2026-10-30: 銅にしていた誤りを直した)
        ("aluminum", r"アルハイス", True),
        ("aluminum", r"アル[ミ三]", False),
        ("copper", r"タフピッチ", False),
        ("copper", r"C\s*(1100|3604)", False),
        ("copper", r"真鍮|黄銅", False),
        ("copper", r"銅", False),
        ("resin", r"POM", False),
        ("resin", r"MC\s*(ナイロン|901|703|501)", False),
        ("resin", r"PEEK|PTFE|ジュラコン|塩ビ|PVC|アクリル|PET|ABS|PPS", False),
        ("resin", r"樹脂|ナイロン|プラスチック", False),
        ("rubber", r"ウレタン|ゴム|シリコン|NBR|EPDM", False),
        ("carbide", r"超硬", False),
        ("steel", r"鋼", False),
    ]
    for key, pattern, guess in checks:
        m = re.search(pattern, t)
        if m:
            return key, m.group(0), guess
    return "unknown", "", False


# ---------------------------------------------------------------- OCR lines
def build_lines(rows: list[dict]) -> list[dict]:
    if not rows:
        return []
    heights = [max(1.0, float(r["y1"]) - float(r["y0"])) for r in rows]
    heights.sort()
    med_h = heights[len(heights) // 2] if heights else 12
    tol = max(7.0, med_h * 0.62)
    ordered = sorted(rows, key=lambda r: (float(r["cy"]), float(r["cx"])))
    lines: list[list[dict]] = []
    means: list[float] = []
    for r in ordered:
        cy = float(r["cy"])
        if not lines or abs(cy - means[-1]) > tol:
            lines.append([r])
            means.append(cy)
        else:
            lines[-1].append(r)
            means[-1] = sum(float(x["cy"]) for x in lines[-1]) / len(lines[-1])
    out = []
    for group in lines:
        toks = sorted(group, key=lambda r: float(r["cx"]))
        out.append({
            "y": sum(float(t["cy"]) for t in toks) / len(toks),
            "x0": min(float(t["x0"]) for t in toks),
            "x1": max(float(t["x1"]) for t in toks),
            "tokens": toks,
            "text": " ".join(str(t.get("text", "")) for t in toks),
        })
    return sorted(out, key=lambda l: l["y"])


def _ensure_lines(ocr: dict) -> list[dict]:
    lines = ocr.get("lines")
    if lines is None:
        lines = build_lines(ocr.get("rows", []))
        ocr["lines"] = lines
    return lines


def _money_tokens(line: dict) -> list[dict]:
    out = []
    for t in line["tokens"]:
        v = money_value(t.get("text"))
        if v is not None:
            out.append({"value": v, "x": float(t["cx"]), "text": str(t.get("text", "")), "token": t})
    return out


def _ints(line: dict, lo: float = 1, hi: float = 9999) -> list[dict]:
    out = []
    for t in line["tokens"]:
        raw = nfkc(t.get("text")).strip()
        if re.fullmatch(r"[0-9]{1,4}", raw):
            v = int(raw)
            if lo <= v <= hi:
                out.append({"value": v, "x": float(t["cx"]), "text": raw})
    return out


# ---------------------------------------------------------------- supplier book
@dataclass
class Supplier:
    key: str
    name: str
    aliases: list[str]
    fax: str
    main: str
    price_range: str
    target: int
    confidence: str
    caps: dict[str, int] = field(default_factory=dict)
    materials: dict[str, int] = field(default_factory=dict)
    scopes: dict[str, int] = field(default_factory=dict)
    note: str = ""

    @property
    def display(self) -> str:
        return self.name

    def has(self, key: str) -> bool:
        return bool(self.caps.get(key, 0))

    @property
    def processes(self) -> list[str]:
        return [k for k in PROCESS_KEYS if self.caps.get(k)]


def _company(key: str):
    try:
        from .company import load
        return load().get(key)
    except Exception:  # noqa: BLE001
        return None


class SupplierBook:
    def __init__(self, rows: list[dict]):
        self.by_key: dict[str, Supplier] = {}
        self.by_name: dict[str, Supplier] = {}
        self._names: list[tuple[str, Supplier]] = []
        own = compact(re.sub(r"(株式|有限|合同)会社|[((].*", "", str(_company("company_name") or "")).strip().split(" ")[0])      # 自社名(db/company.yaml)
        for row in rows:
            key = str(row.get("仕入先ID", "")).strip()
            if not key:
                continue
            caps = {k: int(row.get(label, 0) or 0) for label, k in CAPABILITY_COLUMNS}
            mats = {k: int(row.get(label, 0) or 0) for label, k in MATERIAL_COLUMNS}
            scopes = {k: int(row.get(label, 0) or 0) for label, k in SCOPE_COLUMNS}
            aliases = [a.strip() for a in str(row.get("別名", "") or "").split("/") if a.strip()]
            sup = Supplier(
                key=key,
                name=str(row.get("仕入先名", "") or "").strip(),
                aliases=aliases,
                fax=str(row.get("FAX", "") or "").strip(),
                main=str(row.get("主区分", "") or "").strip(),
                price_range=str(row.get("価格範囲", "") or "").strip(),
                target=int(row.get("見積対象", 1) or 0),
                confidence=str(row.get("信頼度", "") or "").strip(),
                caps=caps,
                materials=mats,
                scopes=scopes,
                note=str(row.get("備考", "") or "").strip(),
            )
            self.by_key[key] = sup
            for name in [sup.name] + aliases:
                if name:
                    self.by_name[compact(name)] = sup
                    # 自社は顧客名として必ず出るので、仕入先照合から外す
                    if not (own and compact(name).startswith(own)):
                        self._names.append((name, sup))
        self._names.sort(key=lambda x: len(compact(x[0])), reverse=True)

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "SupplierBook":
        path = path or (MARKET_DIR / "suppliers.csv")
        if not path.exists():
            return cls([])
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        return cls(rows)

    def match_filename(self, filename: str) -> Optional[Supplier]:
        m = re.match(r"^(?P<prefix>.+?)-(?P<ts>[0-9]{17})\.pdf$", filename, re.I)
        if m:
            prefix = m.group("prefix").strip()
        else:
            prefix = Path(filename).stem
        digits = re.sub(r"\D", "", prefix)
        if digits and len(digits) >= 9:
            sup = self.by_key.get("tel:" + digits)
            if sup:
                return sup
        return self.by_key.get("alias:" + compact(prefix)) or self.by_name.get(compact(prefix))

    def match_text(self, text: str) -> Optional[Supplier]:
        t = compact(text[:2500])
        for name, sup in self._names:
            n = compact(name)
            if len(n) >= 3 and n in t:
                return sup
        return None


# ---------------------------------------------------------------- page meta
def page_text(ocr: dict) -> str:
    return "\n".join(str(r.get("text", "")) for r in ocr.get("rows", []))


def doc_type(text: str) -> str:
    t = nfkc(text)
    if re.search(r"見積回答|お見積り回答|御見積回答", t):
        return "quote_reply"
    if re.search(r"御見積書|お見積書|見積書", t):
        return "quote"
    if re.search(r"注文請書|注文確認書|注文請", t):
        return "order"
    if re.search(r"納品書|ご注文明細回答書", t):
        return "delivery"
    if re.search(r"見積依頼|お見積りください|御見積り依頼|見積りをお願い", t):
        return "request"
    return "other"


def doc_date(text: str) -> str:
    t = nfkc(text)
    patterns = [
        r"(20[0-9]{2})\s*[年./-]\s*([0-9]{1,2})\s*[月./-]\s*([0-9]{1,2})",
        r"令和\s*([0-9]{1,2})\s*年\s*([0-9]{1,2})\s*月\s*([0-9]{1,2})",
    ]
    for i, pat in enumerate(patterns):
        m = re.search(pat, t)
        if m:
            if i == 0:
                y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            else:
                y, mo, d = 2018 + int(m.group(1)), int(m.group(2)), int(m.group(3))
            try:
                return datetime(y, mo, d).strftime("%Y-%m-%d")
            except ValueError:
                pass
    return ""


def doc_no(text: str) -> str:
    t = nfkc(text)
    for pat in [r"見積\s*(?:No|番号)[.:：]?\s*([A-Za-z0-9\-]{3,})", r"注文請書\s*No[.:：]?\s*([A-Za-z0-9\-]{3,})"]:
        m = re.search(pat, t, re.I)
        if m:
            return m.group(1)
    return ""


# ---------------------------------------------------------------- row parsers
def _clean_name(text: str) -> str:
    t = nfkc(text)
    t = re.sub(r"納期\s*[0-9\-~〜日]+", "", t)
    t = re.sub(r"^[0-9]{4,10}\s+", "", t)
    t = re.sub(r"^[-·・]\s*[0-9]{1,3}\s+", "", t)
    t = re.sub(r"^[0-9]{1,3}\s+", "", t)
    t = re.sub(r"\b[0-9]{1,2}\s*時\b", "", t)
    t = re.sub(r"[0-9]{1,4}\s*(枚|個|本|台|組|式)", "", t)
    t = re.sub(r"\s+(枚|個|本|台|組|式|ケ|PCS)$", "", t)
    t = re.sub(r"\s+", " ", t).strip(" /-")
    return t


def _split_drawing_name(name: str) -> tuple[str, str]:
    """図番と品名が1セルに連結されているとき、図番らしい接頭辞を分ける。"""
    m = re.match(r"^([0-9A-Za-z][0-9A-Za-z._/]*(?:-[0-9A-Za-z._/]+)+)\s*([\u3040-\u9fff].*)$", name)
    return (m.group(1), m.group(2)) if m else ("", name)


def _row_from_parts(name: str, drawing: str, material_text: str, process_text: str, spec_text: str,
                    qty: Optional[int], unit: Optional[int], amount: Optional[int], per: str = "個",
                    cfg: Optional[dict] = None) -> Optional[dict]:
    if unit is None and amount is not None and qty:
        if amount % qty == 0:
            unit = amount // qty
    if amount is None and unit is not None and qty:
        amount = unit * qty
    if not qty or qty <= 0 or not unit or unit <= 0:
        return None
    if unit < 5 or (amount is not None and amount < 30):
        # 手書き・OCRの桁崩れ（3円、7円など）を買値として拾わない
        return None
    if amount is None:
        amount = unit * qty
    if amount <= 0:
        return None
    ok = abs(amount - unit * qty) <= max(1, int(round(unit * qty * 0.02)))
    if not ok:
        # 数量・単価・金額の取り違えを疑い、金額を単価×数量で上書きしない
        return None
    clean_name = _clean_name(name)
    if re.fullmatch(r"(送料|運賃|梱包費?|諸経費|消費税|値引(?:き)?|合計|小計|振込手数料)", clean_name):
        # 部品代ではない行を相場に入れない
        return None
    if not _clean_name(drawing):
        split_drawing, split_name = _split_drawing_name(clean_name)
        if split_drawing:
            drawing = split_drawing
            clean_name = split_name
    all_text = " ".join([name, drawing, material_text, process_text, spec_text])
    mat, mat_raw, guess = detect_material(all_text, cfg)
    procs = detect_processes(" ".join([process_text, name, spec_text, material_text]), cfg)
    sizes = parse_sizes(" ".join([spec_text, name]))
    return {
        "name": clean_name,
        "drawing_no": _clean_name(drawing),
        "material": mat,
        "material_raw": mat_raw,
        "material_guess": guess,
        "processes": procs,
        "process_raw": process_text,
        "sizes_mm": sizes,
        "size_text": spec_text,
        "qty": int(qty),
        "unit_price": int(unit),
        "amount": int(amount),
        "per": per,
        "checks": {"amount_ok": ok},
        "flags": [],
    }


def parse_column_table(ocr: dict, supplier: Supplier, cfg: dict) -> list[dict]:
    lines = _ensure_lines(ocr)
    header = None
    columns = None
    best = 0
    for line in lines:
        toks = _merge_header_tokens(line["tokens"])
        fields = []
        for t in toks:
            f = _header_field(t.get("text", ""))
            if f:
                fields.append((f, t))
        keys = {f for f, _ in fields}
        score = len(keys)
        if {"qty", "unit", "amount"} <= keys:
            score += 4
        if score > best and score >= 4:
            best = score
            header = line
            columns = fields
    if not header or not columns:
        return []
    cols = _columns_from_header(columns)
    if not cols:
        return []
    out: list[dict] = []
    stop_re = re.compile(r"合計|小計|消費税|税込|備考|※|PAGE|ページ|以下余白|御見積合計")
    prev_context: Optional[dict] = None
    i = 0
    while i < len(lines):
        line = lines[i]
        if line["y"] <= header["y"] + 4:
            i += 1
            continue
        if stop_re.search(line["text"]):
            break
        cells = _cells_for_line(line, cols)
        has_money = bool(_money_tokens(line))
        qty_cell = cells.get("qty", [])
        has_qty = bool(_ints_from_cells(qty_cell))
        anchor = has_money or has_qty
        if not anchor:
            prev_context = line
            i += 1
            continue
        # 前行の図番・品名、次行の寸法を同じ明細として拾う
        context_lines = []
        if prev_context is not None and line["y"] - prev_context["y"] <= 55:
            if not _money_tokens(prev_context) and not _ints_from_cells(cells.get("qty", [])):
                context_lines.append(prev_context)
        if i + 1 < len(lines) and lines[i + 1]["y"] - line["y"] <= 55:
            nxt = lines[i + 1]
            if not _money_tokens(nxt):
                context_lines.append(nxt)
        qty = None
        qints = _ints_from_cells(qty_cell)
        if qints:
            qty = qints[0]["value"]
        if qty is None:
            m = re.search(r"([0-9]{1,4})\s*(枚|個|本|台|組|式|セット|PCS)", nfkc(line["text"]), re.I)
            if m:
                qty = int(m.group(1))
        unit = _first_money(cells.get("unit", []))
        amount = _first_money(cells.get("amount", []))
        if unit is None and amount is None:
            monies = _money_tokens(line)
            if len(monies) >= 2:
                unit, amount = monies[-2]["value"], monies[-1]["value"]
        if unit is None and amount is not None and qty:
            if amount % qty == 0:
                unit = amount // qty
        if amount is None and unit is not None and qty:
            amount = unit * qty
        name = _cell_text(cells, "name")
        drawing = _cell_text(cells, "drawing")
        spec = _cell_text(cells, "spec")
        material_text = _cell_text(cells, "material")
        proc_text = _cell_text(cells, "note")
        for c in context_lines:
            cc = _cells_for_line(c, cols)
            name = (name + " " + _cell_text(cc, "name")).strip()
            drawing = (drawing + " " + _cell_text(cc, "drawing")).strip()
            spec = (spec + " " + _cell_text(cc, "spec")).strip()
            material_text = (material_text + " " + _cell_text(cc, "material")).strip()
        if not drawing:
            drawing, name = _split_drawing_name(name)
        if not name:
            name = drawing
        row = _row_from_parts(name, drawing, material_text, proc_text, spec, qty, unit, amount, cfg=cfg)
        if row:
            row["parser"] = "column"
            out.append(row)
        prev_context = line
        i += 1
    return out


def _merge_header_tokens(tokens: list[dict]) -> list[dict]:
    pairs = {("品", "名"), ("金", "額"), ("単", "価"), ("数", "量"), ("個", "数"),
             ("図", "番"), ("材", "質"), ("規", "格"), ("寸", "法"), ("備", "考"),
             ("単", "位"), ("重", "量"), ("納", "期")}
    out = []
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if i + 1 < len(tokens):
            n = tokens[i + 1]
            a = nfkc(t.get("text", "")).strip()
            b = nfkc(n.get("text", "")).strip()
            gap = float(n["x0"]) - float(t["x1"])
            limit = 110 if (a, b) == ("品", "名") else 38
            if (a, b) in pairs and gap < limit:
                out.append({"text": a + b, "cx": (float(t["cx"]) + float(n["cx"])) / 2,
                            "x0": t["x0"], "x1": n["x1"]})
                i += 2
                continue
        out.append(t)
        i += 1
    return out


def _header_field(text: str) -> Optional[str]:
    t = compact(text)
    if not t:
        return None
    if t in {"数量", "個数", "員数", "数"}:
        return "qty"
    if t in {"単価", "税抜単価", "単俩", "単価区分"}:
        return "unit"
    if t in {"金額", "価額", "税抜金額", "金額税抜"}:
        return "amount"
    if t in {"品名", "商品名", "品名規格", "図番品名寸法", "品番品名", "墨区"}:
        return "name"
    if t in {"図番", "品番", "図番部番", "品番図番", "製番"}:
        return "drawing"
    if t == "材質":
        return "material"
    if t in {"規格", "寸法", "サイズ"}:
        return "spec"
    if t in {"備考", "摘要", "オプション備考"}:
        return "note"
    if t == "単位":
        return "unit_label"
    if t == "重量":
        return "weight"
    if t in {"NO", "NO."}:
        return "no"
    return None


def _columns_from_header(fields: list[tuple[str, dict]]) -> list[dict]:
    by_field: dict[str, dict] = {}
    for f, t in fields:
        if f in by_field:
            continue
        by_field[f] = {"field": f, "cx": float(t["cx"]), "x0": float(t.get("x0", t["cx"])), "x1": float(t.get("x1", t["cx"]))}
    cols = sorted(by_field.values(), key=lambda c: c["cx"])
    if len(cols) < 2:
        return []
    for i, c in enumerate(cols):
        c["left"] = (cols[i - 1]["cx"] + c["cx"]) / 2 if i else -1e9
        c["right"] = (cols[i + 1]["cx"] + c["cx"]) / 2 if i + 1 < len(cols) else 1e9
    return cols


def _cells_for_line(line: dict, cols: list[dict]) -> dict[str, list[dict]]:
    cells: dict[str, list[dict]] = {}
    for t in line["tokens"]:
        cx = float(t["cx"])
        best = None
        for c in cols:
            if c["left"] <= cx < c["right"]:
                best = c
                break
        if best is None:
            best = min(cols, key=lambda c: abs(c["cx"] - cx))
        cells.setdefault(best["field"], []).append(t)
    return cells


def _ints_from_cells(tokens: list[dict], lo: int = 1, hi: int = 9999) -> list[dict]:
    out = []
    for t in tokens:
        raw = nfkc(t.get("text")).strip()
        if re.fullmatch(r"[0-9]{1,4}", raw):
            v = int(raw)
            if lo <= v <= hi:
                out.append({"value": v, "x": float(t["cx"])})
    return out


def _first_money(tokens: list[dict]) -> Optional[int]:
    for t in tokens:
        v = money_value(t.get("text"))
        if v is not None:
            return v
    return None


def _cell_text(cells: dict[str, list[dict]], field: str) -> str:
    toks = cells.get(field, [])
    return " ".join(str(t.get("text", "")) for t in sorted(toks, key=lambda x: float(x["cx"]))).strip()


def parse_matsumoto(ocr: dict, supplier: Supplier, cfg: dict) -> list[dict]:
    lines = _ensure_lines(ocr)
    out = []
    for i, line in enumerate(lines):
        monies = _money_tokens(line)
        if len(monies) < 2:
            continue
        qints = [x for x in _ints(line) if 600 <= x["x"] <= 790]
        if not qints:
            continue
        qty = qints[0]["value"]
        unit = next((m["value"] for m in monies if 830 <= m["x"] <= 950), None)
        amount = next((m["value"] for m in monies if 950 <= m["x"] <= 1060), None)
        if unit is None or amount is None:
            unit, amount = monies[-2]["value"], monies[-1]["value"]
        nxt = lines[i + 1] if i + 1 < len(lines) and lines[i + 1]["y"] - line["y"] <= 55 else None
        # 松本商店の書式は「材質+6F / 数量 / 単価 / 金額」と「寸法」だけ。
        # 図番・品名の列が無いので、前の行を品名にしない（ヘッダや寸法を拾う）。
        material_text = " ".join(t.get("text", "") for t in line["tokens"] if float(t["cx"]) < 600)
        spec = nxt["text"] if nxt else ""
        row = _row_from_parts("", "", material_text, material_text, spec, qty, unit, amount, cfg=cfg)
        if row:
            row["parser"] = "matsumoto"
            out.append(row)
    return out


def parse_csid(ocr: dict, supplier: Supplier, cfg: dict) -> list[dict]:
    lines = _ensure_lines(ocr)
    out = []
    used: set[int] = set()
    for i, line in enumerate(lines):
        amount_tok = None
        for tok in line["tokens"]:
            tx = nfkc(tok.get("text"))
            if "円" not in tx or "/" in tx:
                continue
            if float(tok["cx"]) < 800:
                continue
            v = money_value(tx)
            if v and v >= 100:
                amount_tok = v
                break
        if amount_tok is None:
            continue
        amount = amount_tok
        # 直前の単価行
        unit = None
        unit_i = None
        for j in range(i - 1, max(-1, i - 5), -1):
            if "円/" in nfkc(lines[j]["text"]):
                mons = _money_tokens(lines[j])
                if mons:
                    unit = mons[-1]["value"]
                    unit_i = j
                    break
        if unit is None:
            continue
        qty = None
        dims_text = ""
        product_text = ""
        drawing = ""
        process_text = lines[unit_i]["text"] if unit_i is not None else ""
        for j in range(i - 1, max(-1, i - 11), -1):
            lt = nfkc(lines[j]["text"])
            m = re.search(r"([0-9]{1,4})\s*枚", lt)
            if m and qty is None:
                qty = int(m.group(1))
            if not dims_text:
                sm = parse_sizes(lt)
                if sm:
                    dims_text = lt
            if not product_text and re.search(r"切板|丸棒|板材|タフピッチ|YH|52S|304", lt):
                product_text = lt
                dm = re.search(r"(?<![0-9])([0-9]{6,10})(?![0-9])", lt)
                if dm:
                    drawing = dm.group(1)
        if qty is None or not dims_text:
            continue
        row = _row_from_parts(product_text or "切板", drawing, product_text, process_text, dims_text, qty, unit, amount, per="枚", cfg=cfg)
        if not row:
            continue
        if not row["processes"] and "切断" in product_text:
            row["processes"] = ["cutting"]
        row["parser"] = "csid"
        out.append(row)
        used.add(i)
    return out


def parse_sinks(ocr: dict, supplier: Supplier, cfg: dict) -> list[dict]:
    lines = _ensure_lines(ocr)
    out = []
    for i, line in enumerate(lines):
        sizes = parse_sizes(line["text"])
        if len(sizes) < 2:
            continue
        qints = [x for x in _ints(line) if x["x"] >= 780]
        if not qints:
            continue
        qty = qints[-1]["value"]
        unit = amount = None
        proc_text = ""
        for j in range(i + 1, min(len(lines), i + 5)):
            lt = nfkc(lines[j]["text"])
            mons = [m for m in _money_tokens(lines[j]) if m["x"] >= 800 and m["value"] >= 100]
            if mons:
                if unit is None:
                    unit = mons[0]["value"]
                elif amount is None:
                    amount = mons[0]["value"]
            if not proc_text and re.search(r"[0-9]\s*F|フライス|面", lt):
                proc_text = lt
        if unit is None or amount is None:
            continue
        name = ""
        # シンクスは「アルハイス 10.00 X 778.00 X 1478.00 4」のように
        # 品名と寸法が同じ行に来る。最初の寸法の前を品名にする。
        head = re.split(r"\s+[0-9]+(?:\.[0-9]+)?\s*[xX]\s*[0-9]", line["text"], maxsplit=1)[0]
        if head and head != line["text"]:
            name = head.strip()
        if not name or len(compact(name)) < 3:
            for j in range(i - 1, max(-1, i - 6), -1):
                lt = nfkc(lines[j]["text"]).strip()
                if re.search(r"アルハイス|アルマイト|メッキ|塗装|アルジェ", lt):
                    name = lt
                    break
        if not name:
            for j in range(i - 1, max(-1, i - 6), -1):
                lt = nfkc(lines[j]["text"]).strip()
                if (lt and not re.search(r"受注後|納期|^[0-9]+$|^[0-9]{1,2}$", lt)
                        and not parse_sizes(lt)
                        and not re.search(r"お客様|備考|加工箇所|摘要|注文|御見積|ページ|P\.", lt)):
                    name = lt
                    break
        row = _row_from_parts(name, "", name, proc_text, line["text"], qty, unit, amount, cfg=cfg)
        if row:
            row["parser"] = "sinks"
            out.append(row)
    return out


def parse_akahoshi(ocr: dict, supplier: Supplier, cfg: dict) -> list[dict]:
    lines = _ensure_lines(ocr)
    header = None
    for line in lines:
        if all(k in compact(line["text"]) for k in ("金額", "個数", "単価", "NO")):
            header = line
            break
    if not header:
        return []
    header_tokens = _merge_header_tokens(header["tokens"])
    cols = []
    for t in header_tokens:
        f = _header_field(t.get("text", ""))
        if f in {"amount", "qty", "unit", "name", "drawing", "no"}:
            cols.append({"field": f, "cx": float(t["cx"])})
    if len(cols) < 4:
        return []
    cols.sort(key=lambda c: c["cx"])
    for i, c in enumerate(cols):
        c["left"] = -1e9 if i == 0 else (cols[i - 1]["cx"] + c["cx"]) / 2
        c["right"] = 1e9 if i + 1 == len(cols) else (cols[i + 1]["cx"] + c["cx"]) / 2
    out = []
    for line in lines:
        if line["y"] >= header["y"] or line["y"] < header["y"] - 260:
            continue
        cells = _cells_for_line(line, cols)
        qints = _ints_from_cells(cells.get("qty", []))
        unit = _first_money(cells.get("unit", []))
        amount = _first_money(cells.get("amount", []))
        if not qints or unit is None or amount is None:
            continue
        name = _cell_text(cells, "name")
        drawing = _cell_text(cells, "drawing")
        if not name:
            # アカホシの用紙は「図番」の右、「No.」の左が品名（SUS 敷板など）。
            draw_c = next((c for c in cols if c["field"] == "drawing"), None)
            no_c = next((c for c in cols if c["field"] == "no"), None)
            lo = draw_c["cx"] if draw_c else 820
            hi = no_c["cx"] if no_c else 1010
            name = " ".join(str(t.get("text", "")) for t in line["tokens"] if lo < float(t["cx"]) < hi)
        if not drawing:
            drawing = " ".join(str(t.get("text", "")) for t in line["tokens"] if 600 <= float(t["cx"]) <= 820)
        spec = drawing if parse_sizes(drawing) else ""
        row = _row_from_parts(name, drawing, "", "", spec, qints[0]["value"], unit, amount, cfg=cfg)
        if row:
            row["parser"] = "akahoshi"
            out.append(row)
    return out


def parse_generic_rows(ocr: dict, supplier: Supplier, cfg: dict) -> list[dict]:
    lines = _ensure_lines(ocr)
    out = []
    for line in lines:
        monies = _money_tokens(line)
        if len(monies) < 2:
            continue
        qty = None
        m = re.search(r"([0-9]{1,4})\s*(枚|個|本|台|組|式|セット|PCS)", nfkc(line["text"]), re.I)
        if m:
            qty = int(m.group(1))
        else:
            qints = [x for x in _ints(line) if x["x"] < monies[-1]["x"]]
            if qints:
                qty = qints[-1]["value"]
        if not qty:
            continue
        unit, amount = monies[-2]["value"], monies[-1]["value"]
        text = " ".join(str(t.get("text", "")) for t in line["tokens"] if not money_value(t.get("text")))
        row = _row_from_parts(text, "", text, text, text, qty, unit, amount, cfg=cfg)
        if row:
            row["parser"] = "generic"
            out.append(row)
    return out


# ---------------------------------------------------------------- scope + records
def _scope_from_price_range(sup: Supplier) -> tuple[dict, str]:
    pr = sup.price_range
    sc = {
        "material_included": int(sup.scopes.get("material_included", 0)),
        "machining_included": int(sup.scopes.get("machining_included", 0)),
        "surface_included": int(sup.scopes.get("surface_included", 0)),
        "heat_included": int(sup.scopes.get("heat_included", 0)),
        "turnkey": int(sup.scopes.get("turnkey", 0)),
    }
    if "全加工" in pr:
        sc.update(material_included=1, machining_included=1, surface_included=1, heat_included=1, turnkey=1)
        return sc, "turnkey"
    if "材料+加工" in pr:
        sc.update(material_included=1, machining_included=1)
        return sc, "material_machining"
    if "加工のみ" in pr:
        sc.update(material_included=0, machining_included=1)
        return sc, "machining_only"
    if "材料のみ" in pr:
        sc.update(material_included=1, machining_included=0)
        return sc, "material_only"
    if "メッキ" in pr:
        sc.update(surface_included=1)
        return sc, "surface_only"
    if "熱処理" in pr:
        sc.update(heat_included=1)
        return sc, "heat_only"
    if "塗装" in pr:
        sc.update(surface_included=1)
        return sc, "coating_only"
    if sc["turnkey"]:
        return sc, "turnkey"
    if sc["material_included"] and sc["machining_included"]:
        return sc, "material_machining"
    if sc["machining_included"]:
        return sc, "machining_only"
    if sc["material_included"]:
        return sc, "material_only"
    if sc["surface_included"]:
        return sc, "surface_only"
    if sc["heat_included"]:
        return sc, "heat_only"
    return sc, "unknown"


def _supplier_processes(sup: Supplier) -> list[str]:
    return [k for k in PRIMARY_ORDER if sup.caps.get(k)]


def _enrich(row: dict, ocr: dict, sup: Optional[Supplier], cfg: dict) -> dict:
    text = page_text(ocr)
    item_text = " ".join([row.get("name", ""), row.get("process_raw", ""), row.get("size_text", ""), row.get("material_raw", "")])
    page_procs = detect_processes(text, cfg)
    item_procs = list(dict.fromkeys(row.get("processes", [])))
    explicit_procs = list(item_procs)
    # 表面処理・熱処理だけの依頼書（ミクロのメッキ見積など）は基本相場から外す。
    surface_page = bool(re.search(r"処理\s*[:：]|めっき|メッキ|アルマイト|クロメート|ニッケル|亜鉛|コーティング", text))
    heat_page = bool(re.search(r"熱処理|焼入|焼入れ|調質|窒化|浸炭", text))
    machining_page = bool(re.search(r"フライス|旋盤|マシニング|切削|研削|放電|ワイヤー|加工", text))
    # 「メッキ費用は含まない」「メッキ処理含む」のような注記だけで
    # 表面処理専用の見積と判定しない。処理条件の明示か専業取引先のときだけ。
    surface_declared = bool(re.search(r"処理\s*[:：]", text)) or "コーティング" in text
    surface_specialist = sup is not None and sup.main in {"表面処理", "メッキ", "塗装"}
    surface_only_page = surface_page and not machining_page and (surface_declared or surface_specialist)
    heat_only_page = heat_page and not machining_page and not surface_page
    if surface_only_page:
        item_procs = [k for k in page_procs if k in SURFACE_KEYS] or ["plating"]
        item_procs = [k for k in PRIMARY_ORDER if k in set(item_procs)]
        explicit_procs = list(item_procs)
    elif heat_only_page:
        item_procs = [k for k in page_procs if k in HEAT_KEYS] or ["heat_treatment"]
        item_procs = [k for k in PRIMARY_ORDER if k in set(item_procs)]
        explicit_procs = list(item_procs)
    if sup is not None and not (surface_only_page or heat_only_page):
        sup_procs = _supplier_processes(sup)
        if not item_procs:
            # 能力が1つだけの会社は工程を推定できる。複数能力の会社は推測しない。
            if len(sup_procs) == 1:
                item_procs = sup_procs
                row.setdefault("flags", []).append("process_inferred")
        elif item_procs == ["resin_cut"] and sup.has("milling"):
            item_procs.append("milling")
    item_procs = [k for k in PRIMARY_ORDER if k in set(item_procs)]
    required = list(dict.fromkeys(page_procs + item_procs))
    sc, scope_key = _scope_from_price_range(sup) if sup else (
        {"material_included": 0, "machining_included": 0, "surface_included": 0, "heat_included": 0, "turnkey": 0}, "unknown")
    if re.search(r"(BOX|ボックス|材料)\s*支給", text):
        sc["material_included"] = 0
    elif "材料込み" in text and "加工" in text:
        # 「材料込み・加工見積」の明示（松長鉄工など）
        sc["material_included"] = 1
        sc["machining_included"] = 1
    surface_required = any(k in required for k in SURFACE_KEYS)
    heat_required = any(k in required for k in HEAT_KEYS)
    # 取引先の「全加工込み」は会社の代表値。このページに表面処理・熱処理の
    # 記載が無ければ、その明細は処理なしとして扱う（シンクスの4F品など）。
    if not surface_required:
        sc["surface_included"] = 0
    elif sup is not None and any(sup.has(k) for k in SURFACE_KEYS):
        sc["surface_included"] = 1
    if not heat_required:
        sc["heat_included"] = 0
    elif sup is not None and any(sup.has(k) for k in HEAT_KEYS):
        sc["heat_included"] = 1
    if sc.get("turnkey") and not (surface_required or heat_required):
        sc["turnkey"] = 0
    if sup is not None and sup.target == 0:
        scope_key = {"メッキ": "surface_only", "熱処理": "heat_only", "塗装": "coating_only"}.get(sup.main, "unknown")
    elif sc["material_included"] and sc["machining_included"] and (sc["surface_included"] or sc["heat_included"]):
        scope_key = "turnkey"
    elif sc["material_included"] and sc["machining_included"]:
        scope_key = "material_machining"
    elif sc["machining_included"]:
        scope_key = "machining_only"
    elif sc["material_included"]:
        scope_key = "material_only"
    elif sc["surface_included"]:
        scope_key = "surface_only"
    elif sc["heat_included"]:
        scope_key = "heat_only"
    if surface_only_page:
        sc = {"material_included": 0, "machining_included": 0, "surface_included": 1, "heat_included": 0, "turnkey": 0}
        scope_key = "surface_only"
        row.setdefault("flags", []).append("surface_only_page")
    elif heat_only_page:
        sc = {"material_included": 0, "machining_included": 0, "surface_included": 0, "heat_included": 1, "turnkey": 0}
        scope_key = "heat_only"
        row.setdefault("flags", []).append("heat_only_page")
    elif "材料込み" in text and "全加工" in text:
        # 「材料込み全加工」「熱処理、メッキ込み」の明示（大栄の大型フレームなど）
        sc = {"material_included": 1, "machining_included": 1,
              "surface_included": int(surface_page), "heat_included": int(heat_page), "turnkey": 1}
        scope_key = "turnkey"
        row.setdefault("flags", []).append("turnkey_text")
    missing = [k for k in required if k not in item_procs]
    # 加工工程の記載が無く、品名が材料・板物のときは「材料のみ」の疑い。
    # 誤って加工相場へ混ぜるより、要確認に回す。
    scope_suspect = bool(
        not explicit_procs
        and re.search(r"敷板|材料|板材|切板|丸棒|角材|鋼板|アルミ板|SUS板|板$", row.get("name", ""))
    )
    base = bool(sup and sup.target) and not sc["surface_included"] and not sc["heat_included"]
    if scope_key in {"surface_only", "heat_only", "coating_only"} or scope_suspect:
        base = False
    matchable = bool(base and (row.get("material") != "unknown" or item_procs or row.get("sizes_mm")))
    if scope_suspect:
        row.setdefault("flags", []).append("scope_suspect")
    if row.get("material") == "unknown":
        # ページ全体から拾うと別明細の材質を混ぜる。材質欄の明示がある時だけ使う。
        decl = re.search(r"材質\s*[:：]\s*([^\n]+)", text)
        if decl:
            mat, raw, guess = detect_material(decl.group(1), cfg)
            if mat != "unknown":
                row["material"], row["material_raw"], row["material_guess"] = mat, raw, guess
    primary = item_procs[0] if item_procs else ""
    pmap = (cfg.get("process_map") or {}).get(primary, {})
    mmap = (cfg.get("material_map") or {}).get(row.get("material", ""), {})
    row.update({
        "process_main": pmap.get("process_main"),
        "process_code": pmap.get("process_code"),
        "grade": mmap.get("grade"),
        "scope_word": (cfg.get("scope_map") or {}).get(scope_key),
        "supplier_key": sup.key if sup else "",
        "supplier_name": sup.name if sup else "",
        "supplier_main": sup.main if sup else "",
        "supplier_price_range": sup.price_range if sup else "",
        "supplier_confidence": sup.confidence if sup else "",
        "processes": item_procs,
        "required_processes": required,
        "missing_processes": missing,
        "scope": scope_key,
        "price_scope": scope_key,
        "material_included": sc["material_included"],
        "machining_included": sc["machining_included"],
        "surface_included": sc["surface_included"],
        "heat_included": sc["heat_included"],
        "surface_required": int(surface_required),
        "heat_required": int(heat_required),
        "base_comparable": base,
        "matchable": matchable,
        "doc_type": doc_type(text),
        "doc_date": doc_date(text),
        "doc_no": doc_no(text),
    })
    return row


def extract_page(ocr: dict, supplier: Optional[Supplier], cfg: Optional[dict] = None) -> list[dict]:
    cfg = cfg or load_process_config()
    text = page_text(ocr)
    if supplier is None:
        return []
    name = supplier.name
    cname = compact(name)
    if "白銅" in cname or ("お見積り回答書" in text and "切板" in text):
        rows = parse_csid(ocr, supplier, cfg) if supplier else parse_csid(ocr, _dummy_supplier(), cfg)
    elif "松本" in cname:
        rows = parse_matsumoto(ocr, supplier, cfg)
    elif "シンクス" in cname:
        rows = parse_sinks(ocr, supplier, cfg)
    elif "アカホシ" in cname:
        rows = parse_akahoshi(ocr, supplier, cfg)
    elif any(compact(x) in cname for x in _company("no_extract_suppliers") or []):
        # 書式が横向き・列ずれでOCRが崩れる仕入先(名前は db/company.yaml の no_extract_suppliers)。誤抽出より未抽出を選ぶ
        rows = []
    else:
        rows = parse_column_table(ocr, supplier, cfg) if supplier else []
        if not rows and supplier:
            rows = parse_generic_rows(ocr, supplier, cfg)
    if not rows and supplier is None:
        rows = parse_generic_rows(ocr, _dummy_supplier(), cfg)
    out = []
    seen = set()
    for row in rows:
        row = _enrich(row, ocr, supplier, cfg)
        key = (row.get("drawing_no"), row.get("name"), row.get("qty"), row.get("unit_price"), row.get("amount"))
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out


def _dummy_supplier() -> Supplier:
    return Supplier(key="", name="", aliases=[], fax="", main="不明", price_range="不明", target=1,
                    confidence="C", caps={}, materials={}, scopes={}, note="")


# ---------------------------------------------------------------- records io
def record_row(rec: dict, margin: Optional[float] = None, mode: str = "markup") -> dict:
    unit = float(rec.get("unit_price") or 0)
    q = quote_price(unit, margin, mode)
    return {
        "source_file": rec.get("source_file", ""),
        "page": rec.get("page", 1),
        "supplier_key": rec.get("supplier_key", ""),
        "supplier_name": rec.get("supplier_name", ""),
        "doc_type": rec.get("doc_type", ""),
        "doc_date": rec.get("doc_date", ""),
        "doc_no": rec.get("doc_no", ""),
        "name": rec.get("name", ""),
        "drawing_no": rec.get("drawing_no", ""),
        "material": rec.get("material", ""),
        "grade": rec.get("grade") or "",
        "material_raw": rec.get("material_raw", ""),
        "material_guess": int(bool(rec.get("material_guess"))),
        "processes": "+".join(rec.get("processes", [])),
        "process_main": rec.get("process_main") or "",
        "process_code": rec.get("process_code") or "",
        "required_processes": "+".join(rec.get("required_processes", [])),
        "missing_processes": "+".join(rec.get("missing_processes", [])),
        "sizes_mm": "x".join(str(int(x)) if float(x).is_integer() else str(x) for x in rec.get("sizes_mm", [])),
        "size_band": size_band(rec.get("sizes_mm", [])),
        "qty": rec.get("qty", 0),
        "qty_band": qty_band(rec.get("qty")),
        "unit": rec.get("per", "個"),
        "buy_unit_price": int(rec.get("unit_price") or 0),
        "buy_amount": int(rec.get("amount") or 0),
        "quote_unit_price": q,
        "scope": rec.get("scope", ""),
        "scope_word": rec.get("scope_word") or "",
        "material_included": rec.get("material_included", 0),
        "machining_included": rec.get("machining_included", 0),
        "surface_included": rec.get("surface_included", 0),
        "heat_included": rec.get("heat_included", 0),
        "base_comparable": int(bool(rec.get("base_comparable"))),
        "matchable": int(bool(rec.get("matchable"))),
        "parser": rec.get("parser", ""),
        "flags": ",".join(rec.get("flags", [])),
    }


def write_records(records: list[dict], out_dir: Optional[Path] = None, margin: Optional[float] = None,
                  mode: str = "markup") -> tuple[Path, Path]:
    out_dir = out_dir or MARKET_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    jl = out_dir / "records.jsonl"
    with jl.open("w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    csv_path = out_dir / "records.csv"
    rows = [record_row(r, margin, mode) for r in records]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else [])
        if rows:
            w.writeheader()
            w.writerows(rows)
    return jl, csv_path


def load_records(path: Optional[Path] = None) -> list[dict]:
    path = path or (MARKET_DIR / "records.jsonl")
    if not path.exists():
        return []
    out = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


# ---------------------------------------------------------------- pricing + aggregation
def _rule_config() -> dict:
    path = CONFIG_DIR / "estimate_rules.yaml"
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _rounding() -> list[dict]:
    rows = _rule_config().get("rounding") or DEFAULT_ROUNDING
    return [{"below": r.get("below"), "unit": float(r["unit"])} for r in rows]


def quote_price(buy: float, margin: Optional[float] = None, mode: str = "markup") -> int:
    """買値→売価。margin 未指定なら config の sell_factor を掛ける。"""
    if margin is None:
        raw = buy * float(_rule_config().get("sell_factor", 1.0))
    elif mode == "gross":
        raw = buy / (1.0 - margin) if margin < 1 else buy
    else:
        raw = buy * (1.0 + margin)
    for row in _rounding():
        if row["below"] is None or raw < row["below"]:
            u = row["unit"]
            return int(math.ceil(raw / u - 1e-9) * u)
    return int(math.ceil(raw))


def _stats(values: list[float]) -> dict:
    values = sorted(values)
    n = len(values)
    if not n:
        return {"n": 0}
    def q(p):
        if n == 1:
            return values[0]
        pos = (n - 1) * p
        lo = int(math.floor(pos))
        hi = int(math.ceil(pos))
        if lo == hi:
            return values[lo]
        return values[lo] * (hi - pos) + values[hi] * (pos - lo)
    return {
        "n": n,
        "min": values[0],
        "p25": q(0.25),
        "median": statistics.median(values),
        "p75": q(0.75),
        "max": values[-1],
        "mean": statistics.mean(values),
    }


def _group_key(rec: dict, level: str) -> tuple:
    procs = rec.get("processes") or []
    primary = next((p for p in PRIMARY_ORDER if p in procs), "unknown")
    if level == "full":
        return (rec.get("price_scope", "unknown"), rec.get("material", "unknown"), primary,
                size_band(rec.get("sizes_mm", [])), qty_band(rec.get("qty")))
    if level == "material_process_size":
        return (rec.get("price_scope", "unknown"), rec.get("material", "unknown"), primary, size_band(rec.get("sizes_mm", [])))
    if level == "material_process":
        return (rec.get("price_scope", "unknown"), rec.get("material", "unknown"), primary)
    if level == "material":
        return (rec.get("price_scope", "unknown"), rec.get("material", "unknown"))
    if level == "process":
        return (rec.get("price_scope", "unknown"), primary)
    return (rec.get("price_scope", "unknown"),)


def aggregate(records: list[dict], margin: Optional[float] = None, mode: str = "markup", min_n: int = 2) -> list[dict]:
    base = [r for r in records if r.get("base_comparable") and r.get("matchable")]
    out = []
    for level in ("full", "material_process_size", "material_process", "material", "process", "all"):
        groups: dict[tuple, list[float]] = {}
        meta: dict[tuple, dict] = {}
        for r in base:
            k = _group_key(r, level)
            groups.setdefault(k, []).append(float(r.get("unit_price") or 0))
            meta.setdefault(k, r)
        for k, vals in groups.items():
            if len(vals) < min_n:
                continue
            st = _stats(vals)
            r = meta[k]
            out.append({
                "level": level,
                "price_scope": k[0] if level != "all" else "all",
                "material": r.get("material", "") if level in ("full", "material_process_size", "material_process", "material") else "",
                "process": next((p for p in PRIMARY_ORDER if p in (r.get("processes") or [])), "") if level in ("full", "material_process_size", "material_process", "process") else "",
                "size_band": k[-2] if level in ("full", "material_process_size") else "",
                "qty_band": k[-1] if level == "full" else "",
                "n": st["n"],
                "buy_min": round(st["min"]),
                "buy_p25": round(st["p25"]),
                "buy_median": round(st["median"]),
                "buy_p75": round(st["p75"]),
                "buy_max": round(st["max"]),
                "quote_median": quote_price(st["median"], margin, mode),
                "quote_p25": quote_price(st["p25"], margin, mode),
                "quote_p75": quote_price(st["p75"], margin, mode),
                "suppliers": sorted({r.get("supplier_name", "") for r in base if _group_key(r, level) == k and r.get("supplier_name")})[:8],
            })
    return out


def write_prices(prices: list[dict], out_dir: Optional[Path] = None) -> Path:
    out_dir = out_dir or MARKET_DIR
    p = out_dir / "market_prices.csv"
    fields = ["level", "price_scope", "material", "process", "size_band", "qty_band", "n",
              "buy_min", "buy_p25", "buy_median", "buy_p75", "buy_max",
              "quote_p25", "quote_median", "quote_p75", "suppliers"]
    with p.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for row in prices:
            rr = dict(row)
            rr["suppliers"] = " / ".join(rr.get("suppliers", []))
            w.writerow({k: rr.get(k, "") for k in fields})
    return p


# ---------------------------------------------------------------- lookup
def _rec_procs(rec: dict) -> set[str]:
    return set(rec.get("processes") or [])


def lookup(records: list[dict], material: str = "", processes: Optional[Iterable[str]] = None,
           sizes: Optional[list[float]] = None, qty: Optional[int] = None,
           margin: Optional[float] = None, mode: str = "markup", min_n: int = 2) -> dict:
    need = set(processes or [])
    base = [r for r in records if r.get("base_comparable") and r.get("matchable")]
    sb = size_band(sizes or [])
    qb = qty_band(qty)
    attempts = [
        ("material+process+size+qty", lambda r: (not material or r.get("material") == material) and need <= _rec_procs(r) and (not sizes or size_band(r.get("sizes_mm", [])) == sb) and (not qty or qty_band(r.get("qty")) == qb)),
        ("material+process+size", lambda r: (not material or r.get("material") == material) and need <= _rec_procs(r) and (not sizes or size_band(r.get("sizes_mm", [])) == sb)),
        ("material+process", lambda r: (not material or r.get("material") == material) and need <= _rec_procs(r)),
        ("material+size", lambda r: (not material or r.get("material") == material) and (not sizes or size_band(r.get("sizes_mm", [])) == sb)),
        ("process+size", lambda r: need <= _rec_procs(r) and (not sizes or size_band(r.get("sizes_mm", [])) == sb)),
        ("process", lambda r: need <= _rec_procs(r)),
        ("all", lambda r: True),
    ]
    for level, fn in attempts:
        hits = [r for r in base if fn(r)]
        if len(hits) >= min_n or (level == "all" and hits):
            vals = [float(r["unit_price"]) for r in hits if r.get("unit_price")]
            st = _stats(vals)
            notes = []
            if any(p in SURFACE_KEYS for p in need):
                notes.append("表面処理は基本相場の対象外。処理費は別枠で確認。")
            if any(p in HEAT_KEYS for p in need):
                notes.append("熱処理は基本相場の対象外。処理費は別枠で確認。")
            scopes = sorted({r.get("price_scope", "") for r in hits})
            if len(scopes) > 1:
                notes.append("価格範囲が混在: " + ", ".join(scopes) + "。材料込み/加工のみを分けて確認。")
            sup = {}
            for r in hits:
                sup[r.get("supplier_name", "")] = sup.get(r.get("supplier_name", ""), 0) + 1
            return {
                "level": level,
                "n": st.get("n", 0),
                "material": material,
                "processes": sorted(need),
                "sizes": sizes or [],
                "size_band": sb,
                "qty": qty,
                "qty_band": qb,
                "stats": st,
                "quote_median": quote_price(st["median"], margin, mode) if st.get("n") else None,
                "quote_p25": quote_price(st["p25"], margin, mode) if st.get("n") else None,
                "quote_p75": quote_price(st["p75"], margin, mode) if st.get("n") else None,
                "suppliers": sorted(sup.items(), key=lambda x: -x[1])[:8],
                "notes": notes,
            }
    return {"level": "none", "n": 0, "stats": {}, "notes": ["該当データなし"]}
