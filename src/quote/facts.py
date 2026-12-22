"""図面の「事実」を人が訂正する(見積アプリの「読み取り内容を訂正」)。

AI の読み取りは間違えることがあるので、ユーザーが画面で直せるようにする。
- 直してよい項目は FIELDS だけ(価格・時間・重量はコードが計算するので対象外)
- 直した内容は rec["fact_edits"] に履歴として残す(いつ・だれが・どの項目を・前→後)。
  履歴は「AIがどこを読み違えやすいか」の記録になり、将来 AI作業手順や類似検索の精度向上に使う
- 「確認済み」にした要確認理由は quality.review_reasons から外し、quality.resolved_reasons に移す
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any, Optional

import yaml

from .normalize import CONFIG_DIR, Catalog

PAGE_KINDS = ["drawing", "assembly_drawing", "quote_doc", "order_doc", "supplier_quote", "spec", "other"]
PRECISION = ["general", "precision", "ultra"]

# key, JSONの場所, 表示名, 型(text/num/choice/bool/sizes/json), 選択肢の出どころ
FIELDS: list[dict] = [
    {"key": "page_kind", "path": ("page_kind",), "label": "ページの種類", "type": "choice", "choices": "page_kind"},
    {"key": "quote_target", "path": ("quote_target",), "label": "見積対象", "type": "bool"},
    {"key": "customer", "path": ("header", "customer"), "label": "客先", "type": "text"},
    {"key": "category", "path": ("category",), "label": "分類(取り込んだサブフォルダ名。自由に変えてよい)", "type": "text"},
    {"key": "customer_dept", "path": ("header", "customer_dept"), "label": "部署", "type": "text"},
    {"key": "contact", "path": ("header", "contact"), "label": "担当", "type": "text"},
    {"key": "drawing_owner", "path": ("header", "drawing_owner"), "label": "図面の会社", "type": "text"},
    {"key": "drawing_no", "path": ("header", "drawing_no"), "label": "図番", "type": "text"},
    {"key": "part_name", "path": ("header", "part_name"), "label": "品名", "type": "text"},
    {"key": "purchased_maker", "path": ("purchased", "maker"), "label": "購入品メーカー(例 MISUMI。購入品と特定できた時だけ)", "type": "text"},
    {"key": "purchased_model", "path": ("purchased", "model"), "label": "購入品型番", "type": "text"},
    {"key": "quantity", "path": ("header", "quantity"), "label": "数量", "type": "num"},
    {"key": "grade_raw", "path": ("material", "grade_raw"), "label": "材質(図面の表記)", "type": "text"},
    {"key": "grade", "path": ("material", "grade"), "label": "材質(正規値)", "type": "choice", "choices": "grade"},
    {"key": "supply_code", "path": ("material", "supply_code"), "label": "仕入区分", "type": "choice", "choices": "supply"},
    {"key": "surface_raw", "path": ("surface", "raw"), "label": "表面処理(図面の表記)", "type": "text"},
    {"key": "surface_code", "path": ("surface", "code"), "label": "表面処理", "type": "choice", "choices": "surface"},
    {"key": "heat_raw", "path": ("heat_treatment", "raw"), "label": "熱処理(図面の表記)", "type": "text"},
    {"key": "heat_code", "path": ("heat_treatment", "code"), "label": "熱処理", "type": "choice", "choices": "heat"},
    {"key": "hardness", "path": ("heat_treatment", "hardness"), "label": "硬度", "type": "text"},
    {"key": "finished_sizes", "path": ("dimensions", "finished_sizes"), "label": "仕上がり寸法(3辺)", "type": "sizes"},
    {"key": "diameter_mm", "path": ("dimensions", "diameter_mm"), "label": "外径(丸物)", "type": "num"},
    {"key": "length_mm", "path": ("dimensions", "length_mm"), "label": "長さ(丸物)", "type": "num"},
    {"key": "tolerance", "path": ("dimensions", "tolerance"), "label": "公差(一番厳しい寸法公差。例 0.05)", "type": "text"},
    {"key": "process_main", "path": ("process_main",), "label": "加工種別", "type": "choice", "choices": "process"},
    {"key": "precision_class", "path": ("precision_class",), "label": "精度", "type": "choice", "choices": "precision"},
    {"key": "setups_estimated", "path": ("features", "setups_estimated"), "label": "段取り数(向き替え)", "type": "num"},
    {"key": "heavy_cut_count", "path": ("features", "heavy_cut_count"), "label": "重切削(か所)", "type": "num"},
    {"key": "light_cut_count", "path": ("features", "light_cut_count"), "label": "軽切削(か所)", "type": "num"},
    {"key": "heavy_cut_volume_cm3", "path": ("features", "heavy_cut_volume_cm3"), "label": "重切削で削る体積(cm³。幅×長さ×深さの合計)", "type": "num"},
    {"key": "light_cut_volume_cm3", "path": ("features", "light_cut_volume_cm3"), "label": "軽切削で削る体積(cm³)", "type": "num"},
    {"key": "step_count", "path": ("features", "step_count"), "label": "段・切欠・輪郭(か所)", "type": "num"},
    {"key": "pocket_count", "path": ("features", "pocket_count"), "label": "ポケット・窓(か所)", "type": "num"},
    {"key": "slot_count", "path": ("features", "slot_count"), "label": "長穴・溝(か所)", "type": "num"},
    {"key": "features", "path": ("features",), "label": "特徴(穴・段取り…)", "type": "json"},
]
BY_KEY = {f["key"]: f for f in FIELDS}


def choices(config_dir=CONFIG_DIR) -> dict[str, list]:
    """選択肢(すべて config の正規値)。[値, 表示名] のリスト。"""
    c = Catalog(config_dir)
    from . import fresh
    rules = fresh.yaml_load(CONFIG_DIR / "estimate_rules.yaml")
    from .estimate import PROCESS_LABEL
    return {
        "page_kind": [[k, k] for k in PAGE_KINDS],
        "grade": [[g, g] for g in c.materials.get("materials", {})],
        "supply": [[f["code"], f["label"]] for f in c.supply["forms"]],
        "surface": [[s["code"], s["label"]] for s in c.processes.get("surface_treatments", [])],
        "heat": [[s["code"], s["label"]] for s in c.processes.get("heat_treatments", [])],
        "process": [[k, PROCESS_LABEL.get(k, k)] for k in (rules.get("main_rate") or {})],
        "precision": [[k, k] for k in PRECISION],
    }


def get(rec: dict, path: tuple) -> Any:
    cur: Any = rec
    for k in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(k)
    return cur


def _set(rec: dict, path: tuple, value: Any) -> None:
    cur = rec
    for k in path[:-1]:
        if not isinstance(cur.get(k), dict):
            cur[k] = {}
        cur = cur[k]
    cur[path[-1]] = value


def current(rec: dict) -> dict:
    """画面に出す今の値。"""
    return {f["key"]: get(rec, f["path"]) for f in FIELDS}


def parse(field: dict, value: Any) -> Any:
    """画面の入力 → JSONに入れる値。空欄は null。"""
    t = field["type"]
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return [] if t == "sizes" else ({} if t == "json" else None)
    if t == "num":
        f = float(value)
        return int(f) if f.is_integer() else f
    if t == "bool":
        return value if isinstance(value, bool) else str(value).lower() in ("1", "true", "yes", "はい")
    if t == "sizes":
        if isinstance(value, list):
            nums = [float(x) for x in value]
        else:
            nums = [float(x) for x in re.split(r"[\s×xX*,、]+", str(value).strip()) if x]
        if len(nums) not in (0, 3):
            raise ValueError("仕上がり寸法は3つ(例: 10 × 21.5 × 1)")
        return sorted(int(x) if x.is_integer() else x for x in nums)
    if t == "json":
        v = json.loads(value) if isinstance(value, str) else value
        if not isinstance(v, dict):
            raise ValueError("特徴は {...} の形で入力")
        return v
    return str(value).strip()


def apply_patch(rec: dict, patch: dict, by: str = "user", note: Optional[str] = None,
                resolved: Optional[list[str]] = None, config_dir=CONFIG_DIR) -> list[dict]:
    """事実を訂正し、変更の履歴を返す(rec を直接書き換える)。値が同じ項目は何もしない。"""
    now = datetime.now().isoformat(timespec="seconds")
    ch = choices(config_dir)
    changes: list[dict] = []
    for key, raw in (patch or {}).items():
        f = BY_KEY.get(key)
        if not f:
            raise ValueError(f"訂正できない項目: {key}")
        new = parse(f, raw)
        if f["type"] == "choice" and new is not None and new not in [c[0] for c in ch[f["choices"]]]:
            raise ValueError(f"{f['label']} は config の正規値だけ(新しい値は config に追加してから): {new}")
        old = get(rec, f["path"])
        if old == new:
            continue
        _set(rec, f["path"], new)
        changes.append({"at": now, "by": by, "field": key, "label": f["label"], "old": old, "new": new})

    # 図面の表記だけ直された時は、正規値を自動で引き直す(正規値も同時に直されていればそちらを優先)
    cat = Catalog(config_dir)
    auto = [("grade_raw", "grade", cat.grade), ("surface_raw", "surface_code", cat.surface)]
    for raw_key, code_key, finder in auto:
        if raw_key in patch and code_key not in patch:
            m = finder(get(rec, BY_KEY[raw_key]["path"]))
            old = get(rec, BY_KEY[code_key]["path"])
            if m.code and m.code != old:
                _set(rec, BY_KEY[code_key]["path"], m.code)
                changes.append({"at": now, "by": "auto", "field": code_key, "label": BY_KEY[code_key]["label"],
                                "old": old, "new": m.code})

    q = rec.setdefault("quality", {})
    for r in resolved or []:
        if r in (q.get("review_reasons") or []):
            q["review_reasons"].remove(r)
            q.setdefault("resolved_reasons", []).append({"reason": r, "at": now, "by": by, "note": note})
            changes.append({"at": now, "by": by, "field": "review_reason", "label": "要確認を確認済みに", "old": r, "new": None})
    if not changes:
        return []
    for c in changes:
        if note:
            c["note"] = note
    rec.setdefault("fact_edits", []).extend(changes)
    if q.get("status") != "SKIP":
        q["status"] = "NEEDS_REVIEW" if q.get("review_reasons") else "OK"
    if "page_kind" in patch or "quote_target" in patch:
        q["status"] = "SKIP" if (rec.get("quote_target") is False or
                                 rec.get("page_kind") not in ("drawing", "assembly_drawing")) else q["status"]
    ex = rec.setdefault("extraction", {})
    if ex.get("status") == "TODO":
        # 解析前の人の入力(ユーザー 2026-10-24): TODO のまま残し、解析は後から行う。人の値はアプリが守る(store.reconcile_human)
        ex["user_prefilled"] = now
        for c in changes:
            c["phase"] = "before_ai"
    elif ex.get("status") is None:
        ex["status"] = "DONE"
        ex["by"] = ex.get("by") or by
        ex["at"] = ex.get("at") or now[:10]
    ex["reviewed_by"], ex["reviewed_at"] = by, now
    return changes
