"""AI(または人)が書いた図面JSONの検査。`python run.py check` で使う。

価格の妥当性ではなく「事実の書き方」が決まり(docs/JSON項目定義.md)に沿っているかを見る。
"""
from __future__ import annotations

from .normalize import Catalog

PAGE_KINDS = {"drawing", "assembly_drawing", "quote_doc", "order_doc", "supplier_quote", "spec", "other"}
PROCESS = {"mill", "lathe", "lathe+mill", "machining5", "resin", "grind", "sheet_cut", "sheet_flat", "sheet_bend", "sheet_weld",
           "cut_weld", "assembly", "other"}       # 2026-10-29: 板金(sheet_flat/bend/weld)を足した
PRECISION = {"general", "precision", "ultra", None}
HOLE_KINDS = {"through", "blind", "tap", "reamer", "counterbore", "pin", "other"}
INT_FEATURES = ["step_count", "pocket_count", "slot_count", "keyway_count", "slit_count", "groove_count", "thread_cut_count",
                "taper_count", "knurl_count", "chamfer_count", "deep_hole_count", "hex_socket_count", "helisert_count",
                "tight_tolerance_dims", "lap_count", "buff_count", "marking_count", "plug_glue_count", "insert_glue_count",
                "grind_faces", "grind_cyl_count", "setups_estimated", "setups_lathe", "faces_to_machine"]


def validate(rec: dict, cat: Catalog | None = None) -> list[str]:
    cat = cat or Catalog()
    e: list[str] = []
    ext = rec.get("extraction") or {}
    if ext.get("status") == "TODO":
        return ["未入力(extraction.status=TODO)"]
    pk = rec.get("page_kind")
    if pk not in PAGE_KINDS:
        e.append(f"page_kind が不正: {pk}")
    if pk not in ("drawing", "assembly_drawing") or rec.get("quote_target") is False:
        if rec.get("quote_target") is not False:
            e.append("図面以外のページは quote_target=false にする")
        return e
    h = rec.get("header") or {}
    if not h.get("part_name"):
        e.append("header.part_name が空")
    # 数量は図面・部品リストに無ければ null のまま(推測で入れない。2026-10-23)。計算の「要確認」に出るので、ここでは見ない
    m = rec.get("material") or {}
    if rec.get("process_main") != "assembly":
        if not m.get("grade"):
            e.append("material.grade が空")
        elif cat.base_price(m["grade"]) is None:
            e.append(f"material.grade『{m['grade']}』が materials.yaml に無い(aliases に追加するか正規名にする)")
        if not m.get("supply_code"):
            e.append("material.supply_code が空(estimate_rules.yaml supply_default を参照)")
        elif m["supply_code"] not in cat.supply_by_code:
            e.append(f"material.supply_code『{m['supply_code']}』が supply_forms.yaml に無い")
    if rec.get("process_main") not in PROCESS:
        e.append(f"process_main が不正: {rec.get('process_main')}")
    if rec.get("precision_class") not in PRECISION:
        e.append(f"precision_class が不正: {rec.get('precision_class')}")
    s = (rec.get("surface") or {}).get("code")
    if s and s not in {x["code"] for x in cat.processes["surface_treatments"]}:
        e.append(f"surface.code『{s}』が processes.yaml に無い")
    ht = (rec.get("heat_treatment") or {}).get("code")
    if ht and ht not in {x["code"] for x in cat.processes.get("heat_treatments", [])}:
        e.append(f"heat_treatment.code『{ht}』が processes.yaml に無い")
    d = rec.get("dimensions") or {}
    fs = d.get("finished_sizes") or []
    if len(fs) != 3:
        e.append("dimensions.finished_sizes は3つ(小さい順)")
    elif fs != sorted(fs):
        e.append("dimensions.finished_sizes は小さい順に")
    if rec.get("process_main") in ("lathe", "lathe+mill") and not (d.get("diameter_mm") and d.get("length_mm")):
        e.append("旋盤物は dimensions.diameter_mm と length_mm を入れる")
    if rec.get("materials"):
        from .multi import clean
        e += clean(rec["materials"])[1]
        if len(rec["materials"]) == 1:
            e.append("materials は材料が2つ以上の時だけ(1つなら書かない)")
    f = rec.get("features") or {}
    for h_ in f.get("holes") or []:
        if not isinstance(h_, dict):
            e.append(f"holes の1つが {{kind, count}} の形になっていない: {h_}")
            continue
        if h_.get("kind") not in HOLE_KINDS:
            e.append(f"holes.kind が不正: {h_.get('kind')}")
        if not isinstance(h_.get("count"), int) or h_["count"] < 1:
            e.append(f"holes.count は1以上の整数: {h_}")
    for k in INT_FEATURES:
        v = f.get(k)
        if v is not None and (not isinstance(v, int) or v < 0):
            e.append(f"features.{k} は0以上の整数")
    if f.get("setups_estimated") is None and rec.get("process_main") not in ("sheet_cut", "assembly"):
        e.append("features.setups_estimated(段取り数)が空")
    if not ext.get("evidence"):
        e.append("extraction.evidence(どこを見て決めたか)が空")
    return e
