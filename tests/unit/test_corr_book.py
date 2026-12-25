"""補正値の履歴・Excel・一部だけの更新・今後の見積だけ・加工屋の参考値(2026-12-25)"""
import io
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import corr_book as cb, partial, price_lock  # noqa: E402
from quote.estimate import Estimator  # noqa: E402

START = {"corr": {"margin_rate": .2, "global": 1, "by_process": {"mill": .86}, "by_material": {"A2017": .658}, "by_material_min": {"A2017": 180}, "by_customer": {"やまね製鉄": 1.1}}, "ptimes": {}}


@pytest.fixture(autouse=True)
def book(tmp_path, monkeypatch):
    for k, v in {"BOOK": tmp_path / "補正値", "KEEP": tmp_path / "補正値" / "控え", "INDEX": tmp_path / "補正値" / "控え" / "履歴.json", "ERAS": tmp_path / "eras.json",
                 "CORR": tmp_path / "c.yaml", "PT": tmp_path / "p.yaml"}.items():
        monkeypatch.setattr(cb, k, v)
    cb._mem.clear(); cb._eras.update(sig=0, val=[])
    import yaml
    cb.CORR.write_text(yaml.safe_dump({**START["corr"], "updated": "x"}, allow_unicode=True), encoding="utf-8")


def rec(at="2026-12-20T09:00:00"):
    return {"id": "T", "page_kind": "drawing", "quote_target": True, "header": {"drawing_no": "T-1", "quantity": 10}, "material": {"grade": "SS400", "supply_code": "HOT_6F"}, "dimensions": {"finished_sizes": [18, 100, 200]},
            "process_main": "mill", "features": {"setups_estimated": 2}, "surface": {"code": "NONE"}, "heat_treatment": {"code": "NONE"}, "quality": {}, "adjust": {}, "extraction": {"status": "DONE", "at": at}, "provenance": {"input_at": at}}


def test_every_save_is_kept_and_any_state_comes_back():
    a = cb.apply(cb.with_values(cb.current(), {"proc|mill": 1.2}), "保存", "pc")
    assert [r["kind"] for r in cb.rows()["rows"]] == ["保存", "最初の値"] and a["changes"][0]["old"] == .86
    cb.apply(cb.current(), "保存", "pc")
    assert len(cb.rows()["rows"]) == 2                                                    # 中身が同じ保存では増えない
    cb.note("バックアップ", "pc", "ためす前", force=True)
    first = cb.rows()["rows"][-1]["id"]
    cb.apply(cb.data_of(first), "戻す", "pc")
    r = cb.rows()
    assert cb.current() == cb.clean(START) and len(r["rows"]) == 4 and r["now"] == r["rows"][0]["id"]          # 戻した事も1行
    cb.CORR.write_text(cb.CORR.read_text(encoding="utf-8").replace("0.86", "0.9"), encoding="utf-8")            # ファイルを直接直した
    cb.apply(cb.with_values(cb.current(), {"global": 1.1}), "保存", "pc")
    assert [x["kind"] for x in cb.rows()["rows"][:2]] == ["保存", "設定ファイルの変更"]


def test_hide_take_and_lost_index():
    cb.note("保存", "pc"); cb.note("バックアップ", "pc", "a", force=True)
    ids = [r["id"] for r in cb.rows()["rows"]]
    cb.hide(ids, True)
    assert all(r["hidden"] for r in cb.rows()["rows"]) and len(list(cb.BOOK.glob("*.xlsx"))) == 2
    (cb.BOOK / "もらった値.xlsx").write_bytes(cb.to_xlsx(cb.with_values(cb.current(), {"proc|lathe": 1.3})))
    t = cb.take("pc")
    assert t["shown"] == 2 and t["added"] == 1 and not t["bad"] and cb.take("pc")["added"] == 0
    assert cb.current() == cb.clean(START)                                                # 取得では補正値は変わらない
    cb.INDEX.write_text("こわれた", encoding="utf-8")
    assert len(cb.rows()["rows"]) == 3
    with pytest.raises(ValueError):
        cb.data_of("../../x")


def _edit(blob, vals):
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(blob))
    for ws in wb:
        for r in ws.iter_rows(min_row=5):
            k = r[8].value
            r[2].value = r[4].value = None
            if k in vals:
                r[2].value, r[4].value = vals[k]
    b = io.BytesIO(); wb.save(b)
    return b.getvalue()


def test_excel_round_trip_and_partial_update():
    assert not cb.parse(cb.to_xlsx(cb.current()))["changes"]                              # 書き出した物をそのまま入れても変わらない
    r = cb.parse(_edit(cb.to_xlsx(cb.current()), {"proc|lathe": (1.5, None), "margin_rate": (25, None)}))
    assert {c["key"]: c["new"] for c in r["changes"]} == {"proc|lathe": 1.5, "margin_rate": 25} and r["rows"] == 2
    assert r["data"]["corr"]["by_process"]["mill"] == .86 and r["data"]["corr"]["margin_rate"] == .25
    bad = cb.parse(_edit(cb.to_xlsx(cb.current()), {"proc|lathe": ("たかい", None), "proc|mill": (999, None)}))
    assert len(bad["bad"]) == 2 and not bad["changes"]


def test_number_of_drawings_is_the_weight():
    x = cb.to_xlsx(cb.current())
    five, many = (cb.parse(_edit(x, {"proc|lathe": (1.5, n)})) for n in (5, 300))
    assert five["data"]["corr"]["by_process"]["lathe"] == 1.1 and abs(many["data"]["corr"]["by_process"]["lathe"] - 1.4688) < .001
    assert cb.parse(_edit(x, {"proc|lathe": (1.5, 5)}), weight=False)["data"]["corr"]["by_process"]["lathe"] == 1.5
    cb.apply(many["data"], "Excelで入力", "pc")                                            # 300枚から出した値は、次の5枚ではほとんど動かない
    nxt = cb.parse(_edit(cb.to_xlsx(cb.current()), {"proc|lathe": (1.0, 5)}))
    assert nxt["data"]["corr"]["by_process"]["lathe"] > 1.45 and nxt["data"]["corr"]["counts"]["proc|lathe"] == 305


def test_company_names_can_be_left_out():
    d = cb.with_values(cb.current(), {"cust|やまね製鉄": 1.1, "shopfix|けずり工業": 500, "shopk|けずり工業": 1.5})
    cb.apply(d, "保存", "pc")
    from openpyxl import load_workbook
    x = cb.to_xlsx(cb.current(), names=False)
    text = " ".join(str(c) for ws in load_workbook(io.BytesIO(x)) for r in ws.iter_rows(values_only=True) for c in r if c)
    assert "やまね" not in text and "けずり" not in text and "会社-" in text
    code = "shopk|" + cb._code("けずり工業")
    r = cb.parse(_edit(x, {code: (1.7, None)}))
    assert [(c["key"], c["new"]) for c in r["changes"]] == [("shopk|けずり工業", 1.7)] and not r["bad"]


def test_only_from_now_on():
    e = Estimator(); e.corr, e.ptimes = cb.current()["corr"], {}
    old = rec(); p0 = e.estimate(old)["unit_price"]
    r = cb.apply(cb.with_values(cb.current(), {"margin_rate": .5}), "保存", "pc", mode="future")
    e.corr = cb.current()["corr"]
    assert r["changes"] and e.estimate(old)["unit_price"] == p0 < e.estimate(rec("2099-01-01T00:00:00"))["unit_price"]
    t = cb.trial(e, cb.current(), [{**old, "estimate": {"unit_price": p0}}])
    assert t["changed"] == 1 and t["avg"] > 0                                             # 試算は「全案件」にした時の値
    price_lock_dir = price_lock.DIR
    try:
        price_lock.DIR = cb.BOOK
        rr = {**old, "adjust": {}, "estimate": e.estimate(old)}
        assert price_lock.lock(e, rr) and price_lock._load(rr["adjust"]["unit_lock"]["basis"])["corr"]["margin_rate"] == .2      # ロックも前の補正値で留める
    finally:
        price_lock.DIR = price_lock_dir
    cb.apply(cb.current(), "保存", "pc", mode="all")
    assert not cb.eras() and e.estimate(old)["unit_price"] > p0


def test_shop_is_only_a_reference():
    e = Estimator(); e.corr, e.ptimes = cb.current()["corr"], {}
    r = rec(); a = e.estimate(r)
    e.corr = cb.with_values(cb.current(), {"shopfix|けずり工業": 500, "shopk|けずり工業": 1.5})["corr"]
    b = e.estimate(r); s = cb.shop_quotes(e.corr, b)[0]
    assert a["unit_price"] == b["unit_price"] and abs(s["yen"] - (500 + 1.5 * b["machining"]["part_yen"])) <= 5
    partial.edit(e, r, "shop", "けずり工業")
    c = e.estimate(r)
    assert c["subcontract"]["yen_per_piece"] == s["yen"] == c["cost_per_piece"]


def test_new_server_starts_from_standard_and_old_server_keeps_its_values(tmp_path, monkeypatch):
    from quote import updater
    monkeypatch.setattr(cb, "DATA", tmp_path)
    cb.prepare(); assert cb.current() == cb.clean(START)                                   # ある物は変えない
    cb.CORR.unlink(); cb.prepare()
    assert cb.changes(cb.first(), cb.current()) == [] and cb.current()["corr"] == {"margin_rate": .2, "global": 1}
    (tmp_path / "db").mkdir(); (tmp_path / "db" / "解析済み索引.tsv").write_text("x", encoding="utf-8")
    monkeypatch.setattr(updater, "_show", lambda rev, f: b"margin_rate: 0.3\nby_process: {mill: 0.7}\n" if f == "config/corrections.yaml" else b"")
    cb.CORR.unlink(); cb.prepare()
    assert cb.current()["corr"] == {"margin_rate": .3, "by_process": {"mill": .7}}


def test_cells_that_differ_from_standard_are_coloured():
    from openpyxl import load_workbook
    ws = load_workbook(io.BytesIO(cb.to_xlsx(cb.current()))).worksheets[0]
    rule = [r for rg in ws.conditional_formatting for r in rg.rules][0]
    assert rule.formula == ['AND($C5<>"",$C5<>$G5)'] and rule.dxf.fill.bgColor.rgb.endswith("F8B26A")
    row = {r[8].value: r for r in ws.iter_rows(min_row=5)}
    assert row["margin_rate"][2].value == row["margin_rate"][6].value == 20 and row["proc|mill"][2].value != row["proc|mill"][6].value


def test_standard_written_in_the_sheet_is_no_change():
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(cb.to_xlsx(cb.current(), est=Estimator())))
    for ws in wb:
        for r in ws.iter_rows(min_row=5):
            if r[2].value is None:
                r[2].value = r[6].value
            if r[8].value == "base|setup_lathe":
                std, r[2].value, r[4].value = r[6].value, 2, 20
    b = io.BytesIO(); wb.save(b)
    ch = cb.parse(b.getvalue())["changes"]
    assert [(c["key"], c["new"]) for c in ch] == [("base|setup_lathe", (std + 2) / 2)]      # 標準のままの行は変わらず、変えた行は標準と半々
