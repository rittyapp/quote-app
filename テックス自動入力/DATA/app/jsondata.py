"""入力フォルダのJSON読込・正規化・検証"""
import json
import re
import unicodedata
from pathlib import Path

import config as cfg

ROW_LIST_KEYS = ["明細", "rows", "items", "lines", "details"]
META_KEYS = {"見積No", "見積NO", "見積番号", "見積no", "estimate_no", "メモ", "comment"}


def _norm(s):
    s = unicodedata.normalize("NFKC", str(s)).strip().lower()
    return re.sub(r"[\s_\-・･()（）]", "", s)


def _build_alias():
    m = {}
    for key, label, _kind, aliases in cfg.COLUMNS:
        for a in [key, label] + aliases:
            m[_norm(a)] = key
    return m


ALIAS = _build_alias()


def list_input_files(folder):
    folder = Path(folder)
    if not folder.exists():
        return []
    files = [p for p in folder.iterdir()
             if p.is_file() and p.suffix.lower() == ".json" and not p.name.startswith(("~", "."))]

    def natkey(p):
        return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", p.name)]
    return sorted(files, key=natkey)


def _read(path):
    raw = Path(path).read_bytes()
    for enc in ("utf-8-sig", "cp932"):
        try:
            return json.loads(raw.decode(enc))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            last = e
    raise ValueError(f"JSONとして読めません: {last}")


def _fmt_value(v):
    if v is None or isinstance(v, bool):
        return ""
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else repr(v)
    return str(v).strip()


class MaterialTable:
    def __init__(self, materials):
        self.by_code = {}
        self.by_name = {}
        for m in materials:
            code = str(m.get("code", "")).strip()
            if not code:
                continue
            self.by_code[code] = m.get("name", "")
            for n in [m.get("name", "")] + list(m.get("aliases", [])):
                if n:
                    self.by_name[_norm(n)] = code

    def resolve(self, value):
        """材質の値 → (コード, 警告)"""
        v = str(value).strip()
        if not v:
            return "", None
        z = unicodedata.normalize("NFKC", v)
        if re.fullmatch(r"\d{1,4}", z):
            code = z.zfill(4)
            if code in self.by_code:
                return code, None
            return code, f"材質番号 {code} はマスタにありません（そのまま入力します）"
        code = self.by_name.get(_norm(z))
        if code:
            return code, None
        return "", f"材質「{v}」の番号が見つかりません（空欄にします。config/materials.json に追加できます）"


def normalize_row(row, mt):
    """1行分 → ({列キー: 文字列}, [警告])"""
    out, warns = {}, []
    if not isinstance(row, dict):
        return out, [f"明細が {{...}} の形ではありません: {str(row)[:40]}"]
    for k, v in row.items():
        if str(k).startswith("_"):
            continue
        key = ALIAS.get(_norm(k))
        if key is None:
            if k not in META_KEYS:
                warns.append(f"未対応の項目「{k}」は無視します")
            continue
        val = _fmt_value(v)
        if key == "材質" and val:
            val, w = mt.resolve(val)
            if w:
                warns.append(w)
        if val:
            out[key] = val
    return out, warns


def extract(obj):
    """JSONの中身 → (メタ情報dict, 明細list)"""
    if isinstance(obj, list):
        return {}, obj
    if isinstance(obj, dict):
        for k in ROW_LIST_KEYS:
            if k in obj and isinstance(obj[k], list):
                meta = {kk: vv for kk, vv in obj.items() if kk != k}
                return meta, obj[k]
        if any(ALIAS.get(_norm(k)) for k in obj):
            return {}, [obj]
    raise ValueError("明細が見つかりません（\"明細\": [...] の形、または明細の配列にしてください）")


def estimate_no_of(meta):
    for k in ("見積No", "見積NO", "見積no", "見積番号", "estimate_no"):
        if str(meta.get(k) or "").strip():
            return str(meta[k]).strip()
    return ""


class Batch:
    def __init__(self):
        self.files = []      # [{path, rows:[{values, warns, index}], estimate_no, error}]
        self.errors = []

    @property
    def rows(self):
        return [(f, r) for f in self.files if not f["error"] for r in f["rows"]]

    @property
    def ok_files(self):
        return [f for f in self.files if not f["error"]]


def load_batch(files, materials):
    mt = MaterialTable(materials)
    b = Batch()
    for p in files:
        entry = {"path": Path(p), "rows": [], "estimate_no": "", "error": None}
        try:
            meta, rows = extract(_read(p))
            entry["estimate_no"] = estimate_no_of(meta)
            for i, r in enumerate(rows, 1):
                values, warns = normalize_row(r, mt)
                if not values:
                    warns.append("値が1つもないため、この明細は飛ばします")
                    continue
                entry["rows"].append({"index": i, "values": values, "warns": warns})
            if not entry["rows"]:
                entry["error"] = "入力できる明細がありません"
        except Exception as e:  # noqa
            entry["error"] = str(e)
        if entry["error"]:
            b.errors.append(f"{Path(p).name}: {entry['error']}")
        b.files.append(entry)
    return b


def merge_defaults(values, defaults, mt_materials):
    """JSONに無い列を初期値で補う（初期値も空なら入力しない）"""
    mt = MaterialTable(mt_materials)
    out = dict(values)
    for k, d in defaults.items():
        d = str(d or "").strip()
        if d and not out.get(k):
            if k == "材質":
                d, _ = mt.resolve(d)
            if d:
                out[k] = d
    return out
