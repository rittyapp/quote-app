"""見積もりの定期見直し(2026-12-22 ユーザー指示: 誤読・要らない工程・過大や過小な工程時間を定期的に見直す)

全部の図面を機械で点検し、「明らかにおかしいかもしれない物」と「解析AIごとの癖」を calibration/見積もり見直し.md に書く。
  - アプリが月に1回、裏で自動で作り直す(控えを読むだけなので NAS も解析AIも使わない)
  - 手で作る: python run.py review
ここは見つけるだけで、値は変えない。統括AIが図面を目で見て確かめ、ルール(config・estimate.py)か読み取りを直す(AGENTS.md「見積もりの定期見直し」)。
"""
from __future__ import annotations

import re
import statistics as st
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from .paths import DATA

OUT = DATA / "calibration" / "見積もり見直し.md"
EVERY_DAYS = 30


def _g(r, *k):
    for i in k:
        r = r.get(i) if isinstance(r, dict) else None
    return r


def family(by) -> str:
    b = str(by or "").lower()
    for k, n in (("muse", "muse"), ("deepseek", "deepseek"), ("gemini", "gemini"), ("sonnet", "Claude Sonnet"), ("opus", "Claude Opus"), ("靴屋", "靴屋の小人")):
        if k in b:
            return n
    return str(by or "(不明)")[:24]


def reader(r) -> str:
    """最初に読んだAI(後で統括AIが訂正した図面も、癖は最初に読んだAIの物として数える)"""
    b = _g(r, "extraction", "by_before")
    return "靴屋の小人" if b == "AI" else family(b or _g(r, "extraction", "by"))


def advice(rec: dict) -> list:
    """読み取りの抜け・取り違えの注意(解析AIが保存した時に返す。値は変えない)"""
    f, out = rec.get("features") or {}, []
    ev = _g(rec, "extraction", "evidence")
    text = " ".join(str(x) for x in (ev.values() if isinstance(ev, dict) else [ev or ""]))
    pm = str(rec.get("process_main") or "")
    if pm in ("sheet_bend", "sheet_weld") and not f.get("blank_sizes_mm"):
        out.append("板金の展開寸法 features.blank_sizes_mm [板厚, 幅, 長さ] が無い(曲げを伸ばした大きさ。概算でよい)")
    if pm == "sheet_bend" and not f.get("bend_count"):
        out.append("曲げの数 features.bend_count が無い")
    if pm in ("sheet_weld", "cut_weld") and not (f.get("weld_length_mm") or f.get("weld_count")):
        out.append("溶接の長さ features.weld_length_mm(か、か所数 weld_count)が無い")
    if pm == "sheet_weld" and not f.get("bend_count") and (f.get("thread_cut_count") or (rec.get("dimensions") or {}).get("diameter_mm")
                                                           or any(isinstance(h, dict) and h.get("kind") in ("tap", "reamer", "counterbore") for h in (f.get("holes") if isinstance(f.get("holes"), list) else []))):
        out.append("板金溶接(sheet_weld)になっているが、丸い素材・ねじ・削りがある。削った部品を溶接する物は 切削溶接(cut_weld)。見積もり依頼.md 3.2d で確かめる")
    if not rec.get("materials") and rec.get("materials_by") != "人" and not pm.startswith("sheet"):      # 溶接は、材料が分かれている目安(2026-12-24 ユーザー指示)
        said = text + " " + " ".join(str(x) for k in ("notes",) for x in (_g(rec, "extraction", k) or []) if isinstance(x, str))
        if f.get("weld_length_mm") or f.get("weld_count") or ("溶接" in said and not re.search("溶接(なし|無し|無い|はない|しない)", said)):
            out.append("溶接の図面なのに materials が無い。素材が2つ以上(フランジ+パイプ、板+丸棒 など)なら materials に分けて書く。1つの素材なら、そのままでよい")
    if not pm.startswith("sheet") and not f.get("geometric_tolerances") and re.search(r"平行度|直角度|平面度|同軸|位置度|真円度|円筒度", text):
        out.append("根拠に幾何公差があるのに features.geometric_tolerances に入っていない")
    if any(re.search("長穴|長孔", str(h.get("note") or "")) for h in f.get("holes") or [] if isinstance(h, dict)) and not f.get("slot_count"):
        out.append("長穴は holes ではなく features.slot_count に数える")
    if isinstance(f.get("fine_holes"), (int, float)) and f.get("fine_holes"):
        out.append("fine_holes は φ0.5以下の穴だけ([{dia_mm, depth_mm, count}] の形)。H7・P6 の精密穴は holes の reamer")
    if f.get("heavy_cut_count") and not f.get("heavy_cut_volume_cm3"):
        out.append("重切削の削る体積 features.heavy_cut_volume_cm3 が無い(貫通の窓・大穴は 周の長さ×板厚×20mm で)")
    if re.search(r"追加加工|追加工", text + str(_g(rec, "header", "part_name"))) and f.get("faces_to_machine") is None and not pm.startswith("sheet"):
        out.append("既製品の追加工なら features.faces_to_machine に、実際に削る面の数だけを書く(切断だけなら 2。削らないなら 0)")
    return out


def odd(rec: dict) -> list:
    """計算結果のおかしい所"""
    out, e = [], rec.get("estimate") or {}
    items = _g(e, "machining", "items") or []
    pm = _g(e, "machining", "part_minutes") or 0
    d = _g(rec, "dimensions", "finished_sizes") or []
    big = max([x for x in d if isinstance(x, (int, float))] or [0])
    if pm > (600 if big > 600 else 300):
        top = max((i for i in items if i.get("kind") == "part"), key=lambda i: i["minutes"], default=None)
        out.append(f"1個の加工が {pm:.0f}分" + (f"(うち {top['name']} {top['minutes']:.0f}分)" if top else ""))
    for i in items:
        if i.get("kind") == "part" and i["minutes"] > 120 and i["minutes"] > pm * 0.7:
            out.append(f"「{i['name']}」だけで {i['minutes']:.0f}分")
    mat, cost = _g(e, "material", "yen_per_piece") or 0, e.get("cost_per_piece") or 0
    if str(rec.get("process_main")).startswith("sheet") and mat > 10000 and mat > cost * 0.8:
        out.append(f"板金なのに材料が原価の{mat / cost * 100:.0f}%({mat:,}円)")
    if (_g(rec, "features", "setups_estimated") or 0) >= 6:
        out.append(f"段取り {_g(rec, 'features', 'setups_estimated')}回")
    return out


def report(recs: list) -> str:
    D = [r for r in recs if r.get("page_kind") == "drawing" and r.get("quote_target") is not False and _g(r, "extraction", "status") not in (None, "TODO")]
    L = [f"# 見積もり見直し({datetime.now():%Y-%m-%d %H:%M}・図面 {len(D)}件)", "",
         "アプリが月に1回、自動で作り直す点検表(`python run.py review` でも作れる)。**疑いであって、間違いとは限らない。** 図面を見て確かめてから直す。", ""]
    A = [(r["id"], reader(r), x) for r in D for x in odd(r)]
    L += [f"## 1. 計算結果がおかしいかもしれない図面({len(A)}件)", ""]
    L += (["| 図面 | 読んだAI | 気になる所 |", "|---|---|---|"] + [f"| {a} | {b} | {c} |" for a, b, c in A[:60]]) if A else ["ありません"]
    B = defaultdict(list)
    for r in D:
        for x in advice(r):
            B[x].append(r)
    L += ["", "## 2. 読み取りの抜け・取り違え", ""]
    for x, rs in sorted(B.items(), key=lambda t: -len(t[1])):
        L.append(f"- **{x}**: {len(rs)}件({', '.join(f'{k} {n}' for k, n in Counter(reader(r) for r in rs).most_common())}) 例: {', '.join(r['id'] for r in rs[:3])}")
    if not B:
        L.append("ありません")
    G = defaultdict(list)
    for r in D:
        G[reader(r)].append(r)
    keys = [("tight_tolerance_dims", "厳しい公差"), ("geometric_tolerances", "幾何公差"), ("step_count", "段"), ("pocket_count", "ポケット"), ("slot_count", "長穴・溝"),
            ("heavy_cut_count", "重切削"), ("light_cut_count", "軽切削")]
    L += ["", "## 3. 解析AIごとの癖(項目を書いた図面の割合)", "", "ほかのAIと大きく違う所が癖。図面の種類の違いもあるので、割合だけで決めつけない。", "",
          "| AI | 図面 | " + " | ".join(n for _, n in keys) + " | 段取り平均 | 1個の分(中央) | 精密・超精密 |", "|---" * (len(keys) + 5) + "|"]
    for k, v in sorted(G.items(), key=lambda t: -len(t[1])):
        if len(v) < 5:
            continue
        pm = [m for m in (_g(r, "estimate", "machining", "part_minutes") for r in v) if m]
        L.append(f"| {k} | {len(v)} | " + " | ".join(f"{sum(bool(_g(r, 'features', f)) for r in v) / len(v) * 100:.0f}%" for f, _ in keys)
                 + f" | {sum(_g(r, 'features', 'setups_estimated') or 0 for r in v) / len(v):.1f} | {st.median(pm) if pm else 0:.0f} | {sum(r.get('precision_class') in ('precision', 'ultra') for r in v) / len(v) * 100:.0f}% |")
    return "\n".join(L) + "\n"


def write() -> Path:
    from . import store
    recs = [r for _, r in store.load_many(store.iter_json("all"), cached=True)]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(report(recs), encoding="utf-8")
    return OUT


def due() -> bool:
    try:
        return time.time() - OUT.stat().st_mtime > EVERY_DAYS * 86400
    except OSError:
        return True
