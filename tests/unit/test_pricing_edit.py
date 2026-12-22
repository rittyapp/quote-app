"""訂正画面の「金額の計算と決定」: 図面だけの調整・決定値・全体ルールの変更・AI推定の補完。"""
import json
import re
import shutil
from datetime import datetime
from pathlib import Path

import yaml

from quote import pricing_edit as pe
from quote.estimate import Estimator
from quote.paths import CONFIG, EXAMPLES


def _rec():
    for p in sorted(EXAMPLES.glob("*.json")):
        r = json.loads(p.read_text(encoding="utf-8"))
        e = Estimator().estimate(r)
        if e.get("status") != "SKIP" and e["machining"]["items"] and e["material"].get("yen_per_piece"):
            return r
    raise AssertionError("見本が無い")


def test_drawing_only_overrides_change_cost():
    est, r = Estimator(), _rec()
    base = pe.view(est, r)["estimate"]
    code = base["machining"]["items"][0]["rate"]
    item = base["machining"]["items"][0]
    adj = pe.clean_adjust({"rule_overrides": {"charge_rates": {code: est.rules["charge_rates"][code] * 2}, "margin_rate": "0.4"},
                           "minutes": {f"{item['kind']}:{item['name']}": item["minutes"] * 2}, "material_yen": "500"})
    v = pe.view(est, r, adj)
    e = v["estimate"]
    assert e["material"]["yen_per_piece"] == 500 and e["material"]["override"]
    assert e["machining"]["yen_per_piece"] > base["machining"]["yen_per_piece"]
    assert e["margin_rate"] == 0.4 and e["unit_price"] >= e["cost_per_piece"] / 0.6 - 1     # 粗利4割 = 原価÷0.6
    assert next(x for x in v["rates"] if x["code"] == code)["drawing"] is not None
    assert (est.corr or {}).get("margin_rate") != 0.4           # 全体のルールは変わらない


def test_save_drawing_keeps_history_and_decided():
    r = _rec()
    ch = pe.save_drawing(r, {"decided": {"cost": "800", "unit_price": "1,100"}, "drawing_factor": 1},
                         {"candidates": [{"supplier": "仕入先A", "quote_yen": "880"}, {"supplier": ""}]}, "試し")
    assert "decided" in ch and "sourcing" in ch
    assert r["adjust"]["decided"]["unit_price"] == 1100
    assert r["sourcing"]["candidates"][0]["quote_yen"] == 880 and len(r["sourcing"]["candidates"]) == 1
    assert r["adjust_history"][-1]["note"] == "試し"
    e = Estimator().estimate(r)
    assert e["decided"]["cost"] == 800                         # 計算値とは別に、決めた値も出る


def test_save_global_rewrites_only_that_line(tmp_path, monkeypatch):
    cfg = tmp_path / "config"; shutil.copytree(CONFIG, cfg)
    doc = tmp_path / "見積ルール.md"; doc.write_text("| ver | 日付 | 内容 |\n", encoding="utf-8")
    monkeypatch.setattr(pe, "RULES", cfg / "estimate_rules.yaml"); monkeypatch.setattr(pe, "CORR", cfg / "corrections.yaml")
    monkeypatch.setattr(pe, "HISTORY_DOC", doc)
    before = (cfg / "estimate_rules.yaml").read_text(encoding="utf-8")
    head, u = re.match(r"(.+?)(?:\.u(\d+))?$", yaml.safe_load(before)["rule_version"]).groups()
    nxt = f"{head}.u{int(u or 0) + 1}"                           # 保存するたびに .u の番号が1つ進む
    done = pe.save_global({"charge_rates": {"MILL": 6200}, "sell_factor": 1.35, "corrections": {"by_customer": {"テスト社": 0.9}}}, "試し")
    after = (cfg / "estimate_rules.yaml").read_text(encoding="utf-8")
    y = yaml.safe_load(after)
    assert y["charge_rates"]["MILL"] == 6200 and y["sell_factor"] == 1.35 and y["rule_version"] == nxt
    assert "# 汎用フライス" in after and len(after.splitlines()) == len(before.splitlines())   # コメントは残る
    assert yaml.safe_load((cfg / "corrections.yaml").read_text(encoding="utf-8"))["by_customer"]["テスト社"] == 0.9
    assert nxt.rsplit(".", 1)[1] in doc.read_text(encoding="utf-8") and len(done) == 3
    assert Estimator(cfg).rules["charge_rates"]["MILL"] == 6200


def test_ai_fills_only_missing_facts():
    r = _rec()
    r["material"]["grade"] = None
    r["ai_estimate"] = {"filled_facts": {"material.grade": {"value": "SS400", "reason": "同じ客先の似た部品"},
                                         "process_main": {"value": "lathe"}}}
    e = Estimator().estimate(r)
    assert e["ai_filled"] == ["AI推定で補った: material.grade = SS400"]   # process_main は読めているので使わない
    assert r["material"]["grade"] is None                      # 事実の欄は変えない
    assert e["status"] != "OK"


def test_updated_at_follows_user_edits(tmp_path, monkeypatch):
    from quote import store
    monkeypatch.setattr(store, "_seen_path", lambda: tmp_path / "seen.json"); monkeypatch.setattr(store, "_SEEN", None)
    p = tmp_path / "x_p001.json"; p.write_text("{}", encoding="utf-8")
    rec = {"id": "x", "provenance": {"processed_at": "2026-10-20T10:00:00"}, "extraction": {"status": "DONE", "at": "2026-10-21"},
           "material": {"grade": "SS400"}, "estimate": {"computed_at": "2026-10-23T00:00:00"}}
    assert store.updated_at(rec, p) == ("2026-10-21T00:00:00", "AIの読み取り")      # 日付だけ → その日。再計算の日時は入れない
    rec["estimate"] = {"computed_at": "2026-10-24T00:00:00"}
    assert store.updated_at(rec, p)[0] == "2026-10-21T00:00:00"                     # 価格の計算し直しでは変わらない
    rec["material"]["grade"] = "S45C"                                               # AI が事実を直した
    t, why = store.updated_at(rec, p)
    assert why == "AIの読み取り" and t >= "2026-10-22"
    t0 = datetime.now()
    at = t0.isoformat(timespec="seconds"); rec["extraction"]["at"] = at               # 日時で書いてあればそれ
    assert store.updated_at(rec, p)[0] == at
    rec["extraction"]["at"] = "2099-01-01T09:00:00"                                  # 未来の時刻(書き間違い)は使わない(2026-10-29)
    assert store.updated_at(rec, p)[0] < "2099"
    rec["extraction"]["at"] = "2026-10-21"
    rec["material"]["grade"] = "SUS304"; ed = (datetime.now()).isoformat(timespec="seconds"); rec["fact_edits"] = [{"at": ed}]   # 人が材質を訂正
    assert store.updated_at(rec, p)[0] == ed and store.updated_at(rec, p)[1] == "人の訂正"           # 人の入力の方が新しい(AI の時刻にはしない)
    # 一覧の並びは「入力日時」の新しい順(2026-11-02 ユーザー指示。更新日の順ではない)
    rows = [{"id": "a", "input_at": "2026-10-01", "updated_at": "2026-10-30"}, {"id": "b", "input_at": "2026-10-22T09:00", "updated_at": "2026-10-22T09:00"}]
    assert [r["id"] for r in store.newest_first(rows)] == ["b", "a"]


def test_recalc_keeps_file_time(tmp_path, monkeypatch):
    import json, os
    from quote import store
    rec = _rec()
    d = tmp_path / "A"; d.mkdir(); p = d / "A_p001.json"
    p.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8"); os.utime(p, (1700000000, 1700000000))
    monkeypatch.setattr(store, "iter_json", lambda scope="work": [p])
    assert store.recalc_all() == 1
    assert int(p.stat().st_mtime) == 1700000000                    # 再計算ではファイルの更新日時が変わらない


def test_corrections_apply_to_cost_not_sell():
    """r10.1 ユーザー指示: 補正は原価(加工費)に掛ける。客先補正だけ売価に掛ける。売価が原価を下回らない。"""
    import copy
    est, r = Estimator(), _rec()
    e0 = est.estimate(r)
    e2 = copy.copy(est); e2.corr = {"global": 1, "by_process": {r["process_main"]: 0.5}, "by_customer": {}, "by_material": {}}
    e = e2.estimate(r)
    assert e["machining"]["yen_per_piece"] == round(e0["machining"]["calc_yen_per_piece"] * 0.5)
    assert e["material"]["yen_per_piece"] == e0["material"]["yen_per_piece"]      # 材料費には掛けない
    assert e["cost_per_piece"] < e0["cost_per_piece"] and not e["below_cost"]
    assert e["unit_price"] >= e["cost_per_piece"]
    cust = (r.get("header") or {}).get("customer")
    e3 = copy.copy(est); e3.corr = {"global": 1, "by_process": {}, "by_customer": {cust: 0.5}, "by_material": {}}
    e = e3.estimate(r)
    assert e["cost_per_piece"] == e0["cost_per_piece"] and e["below_cost"]            # 客先補正は売価だけ。原価割れは印が付く


def test_margin_sell_and_actual_result():
    import copy
    est, r = Estimator(), _rec()
    e2 = copy.copy(est); e2.corr = {"global": 1, "by_process": {}, "by_customer": {}, "by_material": {}, "margin_rate": 0.2}
    e = e2.estimate(r)
    assert e["margin_rate"] == 0.2 and e["price_raw"] == round(e["cost_per_piece"] / 0.8)      # 2割 = 原価÷0.8
    ch = pe.save_actual(r, {"cost": "800", "sell": "1,000", "qty": 2})
    assert ch == ["actual"] and r["actual"]["cost_unit"] == 800 and r["actual"]["sell"]["unit_price"] == 1000
    v = pe.view(e2, r)["result"]
    assert v["actual_margin"] == 0.2 and v["acc_cost"] == round(e["cost_per_piece"] / 800, 3)


def test_cut_counts_and_extra_items_add_minutes():
    """2026-10-23 ユーザー: 切削(重・軽)の項目と、画面で足りない工程を足せること。"""
    import copy
    est, r = Estimator(), _rec()
    base = est.estimate(r)["cost_per_piece"]
    r2 = copy.deepcopy(r); r2.setdefault("features", {}).update(heavy_cut_count=2, light_cut_count=1)
    e2 = est.estimate(r2)
    names = [i["name"] for i in e2["machining"]["items"]]
    assert "重切削(形状の削り出し)" in names and "軽切削" in names and e2["cost_per_piece"] > base
    adj = pe.clean_adjust({"extra_items": [{"name": "切削", "kind": "part", "rate": "MILL", "minutes": "30"}, {"name": "空", "minutes": ""}]})
    assert adj["extra_items"] == [{"name": "切削", "kind": "part", "rate": "MILL", "minutes": 30}]
    e3 = pe.view(est, r, adj)["estimate"]
    it = [i for i in e3["machining"]["items"] if i.get("added")]
    assert len(it) == 1 and it[0]["minutes"] == 30 and e3["cost_per_piece"] > base


def test_remove_empty_inbox_dirs(tmp_path):
    from quote.ingest import remove_empty_dirs
    (tmp_path / "A" / "B").mkdir(parents=True); (tmp_path / "A" / "Thumbs.db").write_bytes(b"x")
    (tmp_path / "C").mkdir(); (tmp_path / "C" / "x.pdf").write_bytes(b"%PDF")
    gone = remove_empty_dirs(tmp_path)
    assert sorted(gone) == ["A", "A/B"] and (tmp_path / "C").exists() and tmp_path.exists()


def test_precision_parts_use_ground_stock():
    """2026-10-23 ユーザー: 精度の高い部品は高精度材料(研削6面)から。人が仕入区分を直していれば変えない。"""
    import copy
    est, r = Estimator(), _rec()
    r = copy.deepcopy(r)
    r["material"].update(grade="SS400", supply_code="HOT_6F", shape="flat"); r["dimensions"] = {"finished_sizes": [26, 38, 66]}
    r["process_main"] = "mill"; r["precision_class"] = "general"; r.setdefault("features", {})["tight_tolerance_dims"] = 0
    plain = est.estimate(r)["material"]
    assert plain["supply_code"] == "HOT_6F" and not plain.get("upgrade_note")
    r["precision_class"] = "precision"
    up = est.estimate(r)["material"]
    assert up["supply_code"] == "GRIND_6G" and up["yen_per_piece"] > plain["yen_per_piece"] and up["upgrade_note"]
    r["fact_edits"] = [{"field": "supply_code", "new": "HOT_6F"}]                  # 人が HOT_6F と決めた
    assert est.estimate(r)["material"]["supply_code"] == "HOT_6F"


def test_list_edit_size_and_subcontract():
    from quote import list_edit
    from quote.estimate import Estimator
    est = Estimator()
    rec = {"id": "s_p001", "page_kind": "drawing", "quote_target": True, "header": {"quantity": 1},
           "material": {"grade": "SS400", "supply_code": "HOT_6F"}, "process_main": "mill", "precision_class": "normal",
           "dimensions": {"finished_sizes": [10, 20, 30]}, "features": {"holes": [], "setups_estimated": 2}, "extraction": {"status": "DONE"}}
    assert "サイズ" in list_edit.apply(est, rec, "size", "9×11×31")
    assert rec["dimensions"]["finished_sizes"] == [9, 11, 31] and rec["fact_edits"][-1]["note"] == "一覧でサイズを入力"
    list_edit.apply(est, rec, "size", "φ20×35")
    assert rec["dimensions"]["diameter_mm"] == 20 and rec["dimensions"]["length_mm"] == 35
    c0 = est.estimate(rec)["cost_per_piece"]
    list_edit.apply(est, rec, "subcontract_yen", "1000")
    e = est.estimate(rec)
    assert e["subcontract"]["yen_per_piece"] == 1000 and e["cost_per_piece"] == c0 + 1000      # 外注費は原価に足すだけ


def test_machining_override_and_back():
    """加工・見積原価の手入力は上書き(図面補正=解析ページの値は変えない)。空にする(解析反映)と解析ページの値に戻る"""
    from quote import list_edit
    from quote.estimate import Estimator
    est = Estimator()
    rec = {"id": "m_p001", "page_kind": "drawing", "quote_target": True, "header": {"quantity": 1},
           "material": {"grade": "SS400", "supply_code": "HOT_6F"}, "process_main": "mill", "precision_class": "normal",
           "dimensions": {"finished_sizes": [10, 20, 30]}, "features": {"holes": [], "setups_estimated": 2},
           "extraction": {"status": "DONE"}, "adjust": {"drawing_factor": 1.2}}
    e0 = est.estimate(rec); ana = e0["machining"]["yen_per_piece"]
    list_edit.apply(est, rec, "machining_yen", "5000")
    e1 = est.estimate(rec)
    assert e1["machining"]["yen_per_piece"] == 5000 and e1["machining"]["analysis_yen_per_piece"] == ana
    assert rec["adjust"]["drawing_factor"] == 1.2                                   # 解析ページの値は変えない
    assert e1["cost_per_piece"] == e0["cost_per_piece"] - ana + 5000
    list_edit.apply(est, rec, "cost", str(e1["cost_per_piece"] + 100))            # 原価を入れても加工の上書きで合わせる
    assert est.estimate(rec)["machining"]["yen_per_piece"] == 5100 and rec["adjust"]["drawing_factor"] == 1.2
    list_edit.apply(est, rec, "machining_yen", "")                                  # 解析反映
    assert est.estimate(rec)["machining"]["yen_per_piece"] == ana and "machining_override" not in rec["adjust"]
