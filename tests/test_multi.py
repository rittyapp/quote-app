import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from quote import hakudo_auto, multi, quote_no as qn, shinx_auto as sa, shinx_web as sx  # noqa: E402
from quote.estimate import Estimator, material_quote_options  # noqa: E402

MATS = [{"name": "フランジ", "shape": "round", "grade_raw": "SUS304D", "grade": "SUS304", "dia": 100, "len": 10, "qty": 1},
        {"name": "リブ", "shape": "plate", "grade": "SUS304", "sizes": [9, 40, 60], "qty": 2},
        {"name": "パイプ", "shape": "pipe", "grade_raw": "SUS304TP", "od": 27.2, "wall": 2.9, "len": 60, "spec": "20A Sch40"}]


def _rec(**k):
    r = {"id": "T_p001", "page_kind": "drawing", "quote_target": True, "header": {"drawing_no": "AA-1", "part_name": "x", "quantity": 1}, "category": "部品", "process_main": "lathe",
         "precision_class": "general", "material": {"grade": "SUS304", "supply_code": "ROUND_MIGAKI", "shape": "round"}, "dimensions": {"finished_sizes": [60, 100, 100], "diameter_mm": 100, "length_mm": 60},
         "features": {"setups_estimated": 1}, "extraction": {"status": "DONE", "at": "2099-01-01", "evidence": {"a": "b"}}, "materials": multi.clean(MATS)[0]}
    r.update(k)
    return r


def test_clean():
    ps, bad = multi.clean(MATS)
    assert not bad and [p["grade"] for p in ps] == ["SUS304"] * 3 and ps[2]["qty"] == 1
    assert "wall" in multi.clean([{"name": "a", "shape": "pipe", "grade": "SUS304", "od": 20, "len": 5}])[1][0]
    assert multi.parts({"materials": ps[:1]}) == [] and multi.parts({}) == []


def test_cost_is_the_sum():
    e = Estimator().estimate(_rec())
    m = e["material"]
    assert len(m["parts"]) == 3 and m["yen_per_piece"] == pytest.approx(sum(x["yen"] * x["qty"] for x in m["parts"]), abs=2)
    r = _rec()
    c = multi.cond_shinx(r, r["materials"][0])
    assert c["ok"] and c["size"] == [13.0, 103.0, 103.0]                  # ステンレスのフランジは、外接する四角の板で
    multi.put(r, "shinx", c["key"], {"ok": True, "unit_price": 1500, "total": 1500, "qty": 1, "web_no": "10000000001", "at": "x"})
    o = material_quote_options(r)[0]
    assert (o["yen"], o["got"], o["of"], o["complete"]) == (1500, 1, 3, False)
    x = Estimator().estimate(r)["material"]
    assert x["parts"][0]["yen"] == 1500 and x["used"] == ["shinx"] and x["picked"] == "自動" and [p["by"] for p in x["parts"]] == ["shinx", None, None]               # 白銅がまだ無い材料は、シンクスを使う
    r["adjust"] = {"material_supplier": "shinx", "material_source": "quote"}
    assert Estimator().estimate(r)["material"]["parts"][0]["yen"] == 1500


def test_single_drawing_is_unchanged():
    a = _rec()
    a.pop("materials")
    m = Estimator().estimate(a)["material"]
    assert "parts" not in m and m["yen_per_piece"]


def test_human_value_wins():
    from quote.ai_tools import _merge
    r = _rec()
    multi.save(r, [])                                                     # 人が「分けない」にした
    assert _merge(r, {"materials": MATS}) and r["materials"] == []
    r = _rec(materials=None)
    assert _merge(r, {"materials": MATS}) == [] and len(r["materials"]) == 3


def test_states():
    r = _rec()
    st = {"qty_mode": "fixed", "qty": 1, "days": 36500, "delivery": "x", "enabled": True}
    assert sa._state(r, st)[0] == "todo" and hakudo_auto._state_of(r)[0] in ("todo", "nocond")
    for p in r["materials"][:2]:
        multi.put(r, "shinx", multi.cond_shinx(r, p)["key"], {"ok": True, "unit_price": 100, "total": 100, "qty": 1})
    assert sa._state(r, st)[0] == "done"


PAGE = """ログアウト<script>mstNohinsakiList[0][0]="001"; mstNohinsakiList[0][1]="納品先A";</script><form action="/SHINXWEB/W002000_zaikomitsumori/Action">
<input name="ACTNO" value=""><input name="CustomerCode" value="9"><input name="NohinsakiName"><input name="NohinsakiCode">%s</form>"""
F = ["KakouName", "KakouCode", "oKakouName", "oKakouCode", "ZaishitsuName", "ZaishitsuCode", "oZaishitsuName", "oZaishitsuCode", "SNP1", "SNP2", "SNP3", "SU", "ShohinCode", "SCenter", "BinCode", "HaiJun",
     "HS1", "HS2", "HS3", "HM", "COrder", "SOrder", "T1", "T2", "W1", "W2", "L1", "L2"]


def _line(i):
    return "".join(f'<input name="Meisai[{i}].MS_{k}">' for k in F) + "".join(f'<input name="Meisai[{i}].OptionEntry.{k}">' for k in ("HyojunSeido_T", "HyojunSeido_W", "HyojunSeido_L", "Heimendo"))


def _hist(rows):
    return "ログアウト" + "".join(f'<input name="ResultData[{i}].{k}" value="{v}">' for i, r in enumerate(rows) for k, v in r.items())


@pytest.fixture
def site(monkeypatch):
    posts, state = [], {"hist": []}

    def req(op, url, data=None, headers=None, timeout=40):
        if "/NewRow/" in url:
            return url, _line(int(url.rsplit("/", 1)[1]))
        if "Action" in url:
            d = dict(data)
            posts.append(d)
            n = len({re.match(r"Meisai\[(\d+)\]", k)[1] for k in d if k.startswith("Meisai")})
            state["hist"] = [{"OrderNo": "10000000009", "MitsumoriDate": "2026/01/02", "Zaishitsu": d[f"Meisai[{i}].MS_ZaishitsuName"], "Size": " X ".join(d[f"Meisai[{i}].MS_SNP{j}"] for j in (1, 2, 3)),
                              "Inzu": d[f"Meisai[{i}].MS_SU"], "Tanka": f"{1000 + i}.0000", "Kingaku": f"{1000 + i}.0000", "HyojunNoki": "中1日", "ShukkaCenter": "関西"} for i in range(n)]
            return url, "ログアウト"
        return url, PAGE % _line(0)

    monkeypatch.setattr(sx, "_req", req)
    monkeypatch.setattr(sx, "_session", lambda: None)
    monkeypatch.setattr(sx, "_zai", lambda op, proc, mat: {"Value": "304", "Text": "SUS３０４"})
    monkeypatch.setattr(sx, "_list", lambda op, path: [{"Snp1": "10.00"}, {"Snp1": "9.00"}])
    monkeypatch.setattr(sx, "_json", lambda op, path, data=None: {"Status": True, "M003SHOHIN": {}})
    monkeypatch.setattr(qn, "shinx_history", lambda op, a, b, **k: _hist(state["hist"]))
    return posts


LINES = [{"tries": [("K", "４Ｆ", "304", [10, 100, 100])], "qty": 1}, {"tries": [("K", "４Ｆ", "304", [9, 40, 60])], "qty": 2}]


def test_one_estimate_number(site):
    r = sx.quote_many(LINES, "納品先A", ("AA1", "部品"))
    assert r["ok"] and [x["unit_price"] for x in r["results"]] == [1000, 1001] and {x["web_no"] for x in r["results"]} == {"10000000009"}
    assert len(site) == 1 and site[0]["ACTNO"] == "ADV" and not any("submitButton" in k for k in site[0])          # 1回だけ・注文はしない
    assert site[0]["Meisai[1].MS_SNP1"] == "9.00" and site[0]["Meisai[1].MS_COrder"] == "AA1"


def test_a_line_that_cannot_be_ordered(site, monkeypatch):
    bad = LINES + [{"tries": [("K", "４Ｆ", "304", [7, 1, 1])], "qty": 1}]
    r = sx.quote_many(bad, "納品先A")
    assert [x["ok"] for x in r["results"]] == [True, True, False] and "在庫" in r["results"][2]["error"]
    assert sx.quote_many(LINES[:1], "納品先A").get("single")


def _weld(**k):
    return _rec(process_main="sheet_weld", features={"setups_estimated": 4, "weld_count": 2, "holes": [{"kind": "through", "dia_mm": 12, "depth_mm": 10, "count": 4}], "thread_cut_count": 1}, **k)


def test_machined_weld_is_not_sheet_weld():
    from quote.ai_tools import _fix_codes
    r = _weld()
    assert any("cut_weld" in x for x in _fix_codes(r)) and r["process_main"] == "cut_weld"
    box = _weld(materials=multi.clean([{"name": "a", "shape": "plate", "grade": "SUS304", "sizes": [3, 50, 90]}, {"name": "b", "shape": "plate", "grade": "SUS304", "sizes": [3, 20, 90]}])[0])
    _fix_codes(box)
    assert box["process_main"] == "sheet_weld"                             # 薄い板だけの箱は板金溶接のまま


def test_cut_weld_estimate():
    from quote.validate import validate
    r = _weld()
    r["process_main"] = "cut_weld"
    e = Estimator().estimate(r)
    names = [i["name"] for i in e["machining"]["items"]]
    assert "溶接" in names and "溶接段取り" in names and "外径・端面加工" in names and any("フライス" in n for n in names) and not any("切り抜き" in n for n in names)
    assert e["machining"]["process_main"] == "cut_weld" and not validate(r)
    assert Estimator().apply(r)["estimate"]["process_label"] == "切削溶接"
    s = [x["label"] for x in Estimator().process_steps(r)]
    assert s.index("旋盤") < s.index("フライス") < s.index("溶接") < s.index("検査")


def test_order_follows_the_numbers_on_the_drawing():
    a, b = {**MATS[0], "no": "②"}, {**MATS[2], "no": 1}
    assert [(p["no"], p["name"]) for p in multi.clean([a, b])[0]] == [(1, "パイプ"), (2, "フランジ")]
    assert [p["name"] for p in multi.clean([MATS[0], b])[0]] == ["フランジ", "パイプ"]              # 番号がそろわない時は、書いた順のまま


def test_number_found_later_shows_in_the_list_even_if_one_part_only():
    from quote import store
    r = _rec()
    k = multi.cond_shinx(r, r["materials"][0])["key"]
    multi.put(r, "shinx", k, {"ok": True, "unit_price": 1500, "total": 1500, "qty": 1, "web_no": None, "at": "x"})
    r = Estimator().apply(r)
    r["material_quote_web"]["shinx"]["items"][k]["web_no"] = "10000000001"                      # 10分ごとの見回りで、後から番号が入った
    s = store.summary(r, Path("【2】見積もり中/x/T_p001.json"))["sup"]["shinx"]
    assert (s["web_no"], s["got"], s["of"]) == ("10000000001", 1, 3)


def test_auto_supplier_for_many_materials():
    """全部そろった材料屋のうち合計の安い方"""
    r = _rec()
    pr = lambda h, s: [{"part": p, "sup": {"hakudo": {"yen": a} if a else {}, "shinx": {"yen": b} if b else {}}} for p, a, b in zip(r["materials"], h, s)]   # noqa: E731
    one = lambda q, adj=None: [multi._order({"adjust": adj or {}}, q, x)[:1] for x in q]   # noqa: E731
    assert one(pr([10, 10, 10], [5, 5, 5])) == [["shinx"]] * 3 and one(pr([10, 10, 10], [1, 1, None])) == [["hakudo"]] * 3
    assert one(pr([10, None, None], [5, 7, None])) == [["shinx"], ["shinx"], []] and one(pr([5, 5, 5], [5, 5, 5])) == [["hakudo"]] * 3
    assert one(pr([10, 10, 10], [5, 5, 5]), {"material_supplier": "hakudo", "material_source": "quote"}) == [["hakudo"]] * 3
    assert one(pr([10, 10, 10], [5, 5, 5]), {"material_source": "calc"}) == [[]] * 3
