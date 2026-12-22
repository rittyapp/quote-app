"""加工工程の時間(1か所あたりの分)と段取りの数え方を、ユーザーが補正値の画面で決める(2026-12-20 ユーザー指示)

config/process_times.yaml
  base:        分類ごとの基本(estimate_rules.yaml の time.per_part / per_lot の値を上書き)。例 tap_each: 1.0
  variants:    今までに出た種類(工程名|条件)ごとの1か所の分。例 "タップ M5|深さ10": 1.2
  setup_count: 段取りの数え方 {default: 読み取りに無い時の回数, lathe_default: 旋盤+フライスの旋盤の回数, add: 足す回数, min, max(0=上限なし)}
"""
from __future__ import annotations

import re
import time
from datetime import datetime
from typing import Optional

import yaml

from .estimate import RULE_LABEL, SETUP_COUNT_DEFAULT, rule_category
from .paths import CONFIG

CONF = CONFIG / "process_times.yaml"
_CACHE: dict = {"at": 0.0, "key": None, "val": None}


def load() -> dict:
    try:
        return yaml.safe_load(CONF.read_text(encoding="utf-8")) or {} if CONF.exists() else {}
    except (OSError, yaml.YAMLError):
        return {}


def _num(v) -> Optional[float]:
    if v in (None, ""):
        return None
    f = float(v)
    return int(f) if f.is_integer() else round(f, 3)


def save(patch: dict) -> list[str]:
    """patch = {"base": {key: 分 | None}, "variants": {vkey: 分 | None}, "setup_count": {...}}。None・空は消す(基本の値に戻す)"""
    c = load()
    done: list[str] = []
    for grp in ("base", "variants"):
        for k, v in (patch.get(grp) or {}).items():
            d = c.setdefault(grp, {}) or {}
            c[grp] = d
            n = _num(v)
            if n is None:
                if k in d:
                    d.pop(k)
                    done.append(f"{k} → 基本に戻す")
            elif d.get(k) != n:
                d[k] = n
                done.append(f"{k} → {n}分")
    sc = patch.get("setup_count")
    if isinstance(sc, dict):
        cur = c.setdefault("setup_count", {}) or {}
        c["setup_count"] = cur
        for k in SETUP_COUNT_DEFAULT:
            if k in sc:
                before = cur.get(k, SETUP_COUNT_DEFAULT[k])
                n = _num(sc[k])
                if n is None or n == SETUP_COUNT_DEFAULT[k]:
                    cur.pop(k, None)
                else:
                    cur[k] = int(n)
                if cur.get(k, SETUP_COUNT_DEFAULT[k]) != before:
                    done.append(f"段取りの数え方 {k} → {cur.get(k, SETUP_COUNT_DEFAULT[k])}")
    c["updated"] = datetime.now().date().isoformat()
    CONF.write_text("# 加工工程の時間(ユーザーが決める値)。設定 → 補正値 →「加工工程の時間」から保存。\n"
                    "# base = 分類ごとの基本の1か所あたりの分 / variants = 種類(工程名|条件)ごとの1か所の分 / setup_count = 段取りの数え方\n"
                    + yaml.safe_dump(c, allow_unicode=True, sort_keys=False), encoding="utf-8")
    _CACHE["at"] = 0
    return done


def _natural(s: str) -> list:
    """名前順(数字は数として比べる: M3 < M4 < M10、φ5.5 < φ6)"""
    out = []
    for t in re.split(r"(\d+(?:\.\d+)?)", str(s or "")):
        out.append((0, float(t), "") if t and t[0].isdigit() else (1, 0.0, t))
    return out


def overview(est) -> dict:
    """今までに出た全部の工程(種類ごと)の出現数と1か所の分、分類ごとの基本、段取りの数え方"""
    from . import store
    key = (CONF.stat().st_mtime if CONF.exists() else 0)
    if _CACHE["val"] is not None and _CACHE["key"] == key and time.time() - _CACHE["at"] < 60:
        return _CACHE["val"]
    c = load()
    var_user = c.get("variants") or {}
    base_user = c.get("base") or {}
    T = est.rules["time"]
    agg: dict = {}
    for _p, rec in store.load_many(store.iter_json("all"), cached=True):
        items = (((rec.get("estimate") or {}).get("machining") or {}).get("items")) or []
        if items and any("vkey" not in it for it in items if not it.get("added")):
            try:                                          # 前の版で計算した図面は、種類の見分け(vkey)が無いのでその場で計算する(保存はしない)
                if (rec.get("extraction") or {}).get("status") != "TODO":
                    items = ((est.estimate(rec).get("machining") or {}).get("items")) or items
            except Exception:  # noqa: BLE001
                pass
        seen = set()
        for it in items:
            if it.get("added") or not it.get("name"):
                continue
            vk = it.get("vkey") or it["name"]
            a = agg.setdefault(vk, {"vkey": vk, "name": it["name"], "detail": vk.split("|", 1)[1] if "|" in vk else "",
                                    "kind": it.get("kind"), "rule": it.get("rule"), "drawings": 0, "places": 0,
                                    "unit_rule": None, "unit_now": None, "rate": it.get("rate")})
            if vk not in seen:
                a["drawings"] += 1
                seen.add(vk)
            a["places"] += int(it.get("count") or 1)
            if it.get("rule"):
                a["rule"] = it["rule"]
            if it.get("vol_cm3") is not None:             # 削る体積から出した工程(重切削・軽切削)。1か所の分は図面ごとに違う
                a["volume"] = True
            if it.get("unit_rule") is not None:
                a["unit_rule"] = it["unit_rule"]
            elif it.get("unit_min") is not None and not it.get("user_unit"):
                a["unit_rule"] = it["unit_min"]
    rules = []
    for kind, sect in (("lot", T.get("per_lot") or {}), ("part", T.get("per_part") or {})):
        for k, v in sect.items():
            if not isinstance(v, (int, float)) or k.endswith(("_ratio", "_ratio_max")):   # 推定の割合は「分」ではないので出さない
                continue
            used = [a for a in agg.values() if a.get("rule") == k]
            rules.append({"key": k, "label": RULE_LABEL.get(k, k), "category": rule_category(k), "kind": kind,
                          "default": v, "user": base_user.get(k), "drawings": sum(a["drawings"] for a in used),
                          "places": sum(a["places"] for a in used)})
    for vk, v in var_user.items():                    # 人が決めた種類は、今の図面に無くても出す(0分にして消えた物も戻せるように)
        if vk not in agg:
            agg[vk] = {"vkey": vk, "name": vk.split("|", 1)[0], "detail": vk.split("|", 1)[1] if "|" in vk else "", "kind": None,
                       "rule": None, "drawings": 0, "places": 0, "unit_rule": None, "rate": None}
    variants = []
    for a in agg.values():
        r = a.get("rule")
        base = base_user.get(r) if r and base_user.get(r) is not None else ((T.get("per_lot") or {}).get(r) or (T.get("per_part") or {}).get(r))
        a["category"] = rule_category(r) if r else ("段取り・準備" if a.get("kind") == "lot" else "その他")
        a["unit_base"] = base if base is not None and not a.get("volume") else a.get("unit_rule")
        if a.get("volume") and not a.get("detail"):
            a["detail"] = "削る体積から計算(基本は 1cm³あたりの分・1か所の固定分)"
        a["user"] = var_user.get(a["vkey"])
        variants.append(a)
    order = {c: i for i, c in enumerate(["段取り・準備", "外形・形状", "穴", "精度", "研削・仕上げ", "板金", "検査", "その他"])}
    variants.sort(key=lambda a: (order.get(a["category"], 99), _natural(a["name"]), _natural(a.get("detail") or "")))   # 分類ごと・名前順(2026-12-20 ユーザー指示)
    rules.sort(key=lambda r: (order.get(r["category"], 99), r["kind"] != "lot", r["key"]))
    val = {"rules": rules, "variants": variants, "setup_count": {**SETUP_COUNT_DEFAULT, **(c.get("setup_count") or {})},
           "setup_count_default": SETUP_COUNT_DEFAULT, "categories": list(order)}
    _CACHE.update(at=time.time(), key=key, val=val)
    return val
