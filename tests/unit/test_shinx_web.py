"""シンクスの見積(2026-12-22)。本物のシンクスには接続しない"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import shinx_web as sx  # noqa: E402

LOGIN = ('<form action="/x"><input name="q"></form><form action="/SHINXWEB/W001000_login/W001000_login" method="post">'
         '<input name="__RequestVerificationToken" type="hidden" value="TT"><input name="LoginID"><input name="Password" type="password"></form>')


def _fake(monkeypatch, after):
    sent = []

    def req(op, url, data=None, headers=None, timeout=40):
        sent.append((url, data))
        return (("https://h/SHINXWEB/W001000_login", LOGIN) if data is None else after)
    monkeypatch.setattr(sx, "_req", req)
    return sent


def test_login_ok(monkeypatch):
    sent = _fake(monkeypatch, ("https://h/SHINXWEB/W002000_zaikomitsumori", "<a>ログアウト</a>"))
    sx._login(None, "u", "p")
    assert sent[1][0].endswith("/W001000_login/W001000_login")
    assert sent[1][1]["__RequestVerificationToken"] == "TT" and sent[1][1]["LoginID"] == "u"


def test_login_ng_is_not_saved(monkeypatch):
    _fake(monkeypatch, ("https://h/SHINXWEB/W001000_login", '<span class="field-validation-error">IDが違います</span>'))
    saved = []
    monkeypatch.setattr(sx.hw, "_cred_write", lambda *a: saved.append(a))
    r = sx.save_account("u", "p")
    assert not r["ok"] and "IDが違います" in r["message"] and not saved
    with pytest.raises(sx.LoginError):
        sx._login(None, "u", "p")


def test_token_is_hidden_in_capture():
    assert "ABC" not in sx._hide('<input name="__RequestVerificationToken" type="hidden" value="ABC" />')


# ---------------- 見積 ----------------
PAGE = """<a>ログアウト</a><script>mstNohinsakiList[0] = []; mstNohinsakiList[0][0] = "000002"; mstNohinsakiList[0][1] = "見本工業";
mstNohinsakiList[1][0] = "000003"; mstNohinsakiList[1][1] = "見本商会【指定】1234";</script><form action="/SHINXWEB/W002000_zaikomitsumori/Action" method="post">
<input name="CustomerCode" type="hidden" value="C1"><input name="ACTNO" type="hidden"><input type="radio" name="OptionCopy" value="xoff" checked>""" + "".join(
    f'<input name="{n}">' for n in ["NohinsakiName", "NohinsakiCode"] + ["Meisai[0].MS_" + k for k in (
        "T1 T2 W1 W2 L1 L2 SCenter BinCode HaiJun ShohinCode KakouCode KakouName oKakouCode oKakouName ZaishitsuName ZaishitsuCode oZaishitsuName oZaishitsuCode "
        "SNP1 SNP2 SNP3 SU HS1 HS2 HS3 HM COrder SOrder").split()] + ["Meisai[0].OptionEntry." + k for k in ("HyojunSeido_T", "HyojunSeido_W", "HyojunSeido_L", "Heimendo")]) + "</form>"
RESULT = '<a>ログアウト</a><div>見積単価 標準納期</div><td>＠&nbsp;1,308</td><td></td><td>¥</td><td>13,080</td><td>受注後中1日</td><td>関西</td>'


@pytest.fixture()
def site(monkeypatch, tmp_path):
    import json
    posts = []

    def req(op, url, data=None, headers=None, timeout=40):
        if "ZaishitsuList" in url:
            return url, json.dumps([{"Value": "004303", "Text": "SUS３０３"}, {"Value": "000052", "Text": "Ａ５０５２Ｐ"}])
        if "Snp1List" in url:
            return url, json.dumps([{"Snp1": "10.00"}])
        if "GetShohin" in url:
            q = json.loads(data)
            if float(q["Snp3"]) > 900:
                return url, json.dumps({"Status": False, "ErrorMessage1": "加工範囲外です", "ErrorMessage2": None})
            return url, json.dumps({"Status": True, "M003SHOHIN": {"HANM003001": "S1"}, "SCenter": "2", "HS1": " ", "HS2": "0.05", "HS3": "0.05"})
        if data is None:
            return url, PAGE
        posts.append(dict(data))
        return url, RESULT
    monkeypatch.setattr(sx, "_req", req)
    monkeypatch.setattr(sx, "_session", lambda: None)
    monkeypatch.setattr(sx, "CACHE", tmp_path)
    sx._lists.clear()
    return posts


def test_quote_fills_the_form_like_the_page(site):
    r = sx.quote("K", "４Ｆ", "303", [10, 30, 150], 10, "1234")
    assert (r["ok"], r["unit_price"], r["total"], r["delivery"], r["center"]) == (True, 1308, 13080, "受注後中1日", "関西")
    p = site[0]
    assert p["ACTNO"] == "ADV" and p["NohinsakiCode"] == "000003" and p["Meisai[0].MS_SNP3"] == "150.00" and p["Meisai[0].MS_SU"] == "10"
    assert (p["Meisai[0].MS_T1"], p["Meisai[0].MS_W1"]) == ("", "1") and p["Meisai[0].MS_ZaishitsuCode"] == "004303" and p["Meisai[0].MS_ShohinCode"] == "S1"


def test_disc_uses_next_stock_thickness(site):
    r = sx.quote("M", "AL板　円形切断", "52", [6, 85], 10, "1234")
    p = site[0]
    assert r["ok"] and (p["Meisai[0].MS_SNP1"], p["Meisai[0].MS_SNP2"], p["Meisai[0].MS_SNP3"], p["Meisai[0].MS_W1"]) == ("10.00", "85.00", "", "")
    assert r["spec"].endswith("10x85")


def test_quote_refusals_do_not_submit(site):
    assert sx.quote("K", "４Ｆ", "303", [11, 30, 150], 10, "1234")["kind"] == "input"          # 在庫に無い板厚
    assert "加工範囲外" in sx.quote("P", "６Ｆ", "303", [11, 30, 1500], 10, "1234")["error"]
    assert sx.quote("P", "６Ｆ", "303", [11, 30, 150], 10, "9999")["kind"] == "setting"        # 納品先が無い
    assert not site


def test_cond_and_state():
    from quote import shinx_auto as sa
    st = {"qty": 10, "days": 60, "delivery": "1234", "enabled": True}
    base = {"extraction": {"status": "OK", "at": "2999-01-01"}, "process_main": "mill", "material": {"grade": "A5052"}, "dimensions": {"finished_sizes": [85, 12, 36]}}
    c = sa.cond(base, st)
    assert c["mat"] == "52" and c["size"] == [12, 36, 85] and [x[0] for x in c["procs"]] == ["K", "P"] and c["key"] == "52|12x36x85|10"
    assert sa._state(base, st)[0] == "todo"
    rec = {**base}
    sa.put(rec, c, {"ok": True, "unit_price": 500, "total": 5000, "qty": 10, "at": "x"})
    assert sa._state(rec, st)[0] == "done"
    from quote.estimate import material_quote_options, material_quote_price
    assert [o["supplier"] for o in material_quote_options(rec)] == ["shinx"]
    assert material_quote_price(rec)["yen"] == material_quote_price(rec, "shinx")["yen"] == 500      # 白銅が無ければシンクス(2026-12-24)
    assert material_quote_price({**rec, "dimensions": {"finished_sizes": [90, 12, 36]}}) is None        # 寸法を直した後の、前の寸法の値段は使わない
    sa.put(rec, {**c, "key": "x"}, {"ok": False, "error": "無い"})
    assert "confirmed" not in rec["material_quote_web"]["shinx"]
    d = {**st, "qty_mode": "drawing"}
    assert sa.cond({**base, "header": {"quantity": 3}}, d)["qty"] == 3 and sa.cond(base, d)["qty"] == 10 and sa.cond({**base, "header": {"quantity": 3}}, st)["qty"] == 10
    assert not sa.cond({**base, "material": {"grade": "S45C"}}, st)["ok"]
    assert sa.cond({**base, "material": {"grade": "A5056"}, "dimensions": {"diameter_mm": 20, "length_mm": 50}}, st)["procs"][0][0] == "D"
    r = sa.cond({**base, "dimensions": {"diameter_mm": 82, "length_mm": 3}}, st)
    assert r["alts"] == [{"proc": "M", "name": "AL板　円形切断", "mat": "52", "size": [6.0, 85.0]}] and r["key"].endswith("|円形")


def test_dimcheck_view():
    from quote import dimcheck as dc
    assert dc.numbers(["1,200", "φ20.5", "4-M5", "12,5", "R3"]) == [3, 4, 5, 12.5, 20.5, 1200]
    base = {"extraction": {"status": "OK"}, "dimensions": {"finished_sizes": [10, 30, 151]}}
    one = {**base, "dimcheck": {"v": 1, "src": "ocr", "nums": [1, 2, 10, 30, 150]}}
    assert dc.view(one) is None and dc.needs(one)                               # 1つ目の読み方だけでは印を付けない
    two = {**one, "dimcheck": {**one["dimcheck"], "src": "two"}}
    assert dc.view(two) == {"miss": [151], "src": "two"} and not dc.needs(two)
    assert dc.view({**two, "fact_edits": [{"field": "finished_sizes"}]}) is None  # 人が直した寸法には付けない
    assert dc.view({**two, "dimcheck": {"src": "two", "nums": [1]}}) is None
    assert dc.view({"dimensions": {"finished_sizes": [6, 6, 43.1]}, "dimcheck": {"src": "two", "nums": [1, 2, 3, 6, 431]}}) is None      # 小数点の読み落とし
    assert dc.view({"dimensions": {"diameter_mm": 1.498, "length_mm": 25.8}, "dimcheck": {"src": "two", "nums": [0.8, 1.2, 1.4, 6, 25.8]}})["miss"] == [1.498]


def test_dimcheck_blobs_find_lonely_digits():
    np = pytest.importorskip("numpy")
    cv2 = pytest.importorskip("cv2")
    from quote import dimcheck as dc
    g = np.full((400, 600), 255, np.uint8)
    cv2.line(g, (20, 200), (580, 200), 0, 2)
    cv2.putText(g, "8", (300, 190), cv2.FONT_HERSHEY_SIMPLEX, 1, 0, 2)
    cv2.putText(g, "120", (60, 100), cv2.FONT_HERSHEY_SIMPLEX, 1, 0, 2)
    assert len(dc._blobs(g)) == 2


# ---------------- 注番(2026-12-23) ----------------
def test_order_numbers():
    assert sx.order_no("AA11-BB2-3333-44C") == "AA11BB2333344C"                     # ちょうど14桁
    assert sx.order_no("AA11-BB2-3333-44C005") == "1BB2333344C005" and sx.order_no("AA11-BB2-3333-44C006") == "1BB2333344C006"   # 長い時は末尾(枝番が残る)
    assert sx.order_no("X-100 見本5") == "X100見本5" and sx.order_no("①②🙂") == "12" and sx.order_no(None) == ""
    assert sx._width(sx.order_no("あいうえおかきくけこ1")) <= 14
    assert sx.order_to("CASE001-01~06") == "CASE001-01~06" and sx.order_to("見本2026") == "見本2026"
    assert sx.order_to("a`<b>&#1;\n🙂") == "ab#1;" and sx._width(sx.order_to("あ" * 40)) == 30


def test_numbers_go_into_the_form(site):
    r = sx.quote("K", "４Ｆ", "303", [10, 30, 150], 10, "1234", notes=["ABC1", "分類1"])
    assert r["notes"] == ["ABC1", "分類1"] and site[0]["Meisai[0].MS_COrder"] == "ABC1" and site[0]["Meisai[0].MS_SOrder"] == "分類1"


def test_requote_only_when_number_changed(tmp_path, monkeypatch):
    from quote import shinx_auto as sa, store
    import json
    st = {"qty": 10, "days": 60, "delivery": "1234", "enabled": True}
    rec = {"id": "a_p001", "extraction": {"status": "OK", "at": "2999-01-01"}, "process_main": "mill", "material": {"grade": "A5052"}, "category": "R1",
           "header": {"drawing_no": "AB-01"}, "dimensions": {"finished_sizes": [85, 12, 36]}}
    c = sa.cond(rec, st)
    sa.put(rec, c, {"ok": True, "unit_price": 500, "total": 5000, "qty": 10, "at": "x"})        # 前の版で取った物(番号なし)
    p = tmp_path / "a_p001.json"
    p.write_text(json.dumps(rec), encoding="utf-8")
    monkeypatch.setattr(sa, "_base_file", lambda: tmp_path / "n.json")
    monkeypatch.setattr(sa, "_BASE", {})
    monkeypatch.setattr(sa, "settings", lambda: st)
    monkeypatch.setattr(store, "iter_json", lambda s="all": [p])
    monkeypatch.setattr(store, "load_many", lambda ps, **k: [(x, json.loads(x.read_text(encoding="utf-8"))) for x in ps])
    monkeypatch.setattr(store, "load", lambda x: json.loads(x.read_text(encoding="utf-8")))
    monkeypatch.setattr(store, "save", lambda x, r: x.write_text(json.dumps(r), encoding="utf-8"))
    sa.baseline()
    assert sa._state(rec, st)[0] == "done"                                                      # 前の物は、番号が変わるまで取り直さない
    rec["header"]["drawing_no"] = "AB-02"
    assert sa._state(rec, st)[0] == "todo"
    p.write_text(json.dumps(rec), encoding="utf-8")
    sent, ans = [], {"ok": False, "kind": "input", "error": "だめ"}

    class E:
        def apply(self, r):
            return r
    import threading
    monkeypatch.setattr(sx, "quote", lambda *a, **k: sent.append(k["notes"]) or dict(ans))
    sa.run_one(E, threading.Lock())
    r2 = store.load(p)
    assert sent[0] == ["AB02", "R1"] and r2["material_quote_web"]["shinx"]["confirmed"] == c["key"] and sa._state(r2, st)[0] == "done"   # 失敗しても値段は残り、繰り返さない
    r2["category"] = "R2"
    p.write_text(json.dumps(r2), encoding="utf-8")
    ans.clear(); ans.update(ok=True, unit_price=510, total=5100, qty=10, at="y", notes=["AB02", "R2"])
    sa.run_one(E, threading.Lock())
    r3 = store.load(p)
    assert sent[-1] == ["AB02", "R2"] and r3["material_quote_web"]["shinx"]["items"][c["key"]]["unit_price"] == 510 and sa._state(r3, st)[0] == "done"
    assert sa.run_one(E, threading.Lock()) is None


def test_cheaper_supplier_is_picked_and_colored(tmp_path, monkeypatch):
    """白銅とシンクスの安い方を自動で。人が変えた時だけ「人」、自動と同じ物に戻したら「自動」(2026-12-24 ユーザー指示)"""
    import json
    from quote import estimate, shinx_auto as sa, store
    from quote.estimate import Estimator
    rec = {"id": "T_p001", "page_kind": "drawing", "header": {"drawing_no": "AA-1", "quantity": 1}, "extraction": {"status": "DONE", "at": "2999-01-01"}, "process_main": "mill", "precision_class": "general",
           "material": {"grade": "A5052"}, "dimensions": {"finished_sizes": [12, 36, 85]}, "features": {"setups_estimated": 1}}
    sa.put(rec, sa.cond(rec), {"ok": True, "unit_price": 897, "total": 897, "qty": 1, "at": "x"})
    hk = {"yen": 900}
    real = estimate.material_quote_options
    monkeypatch.setattr(estimate, "material_quote_options", lambda r: [{"supplier": "hakudo", "supplier_label": "白銅", "label": "白銅単品", "yen": hk["yen"], "source": "Web", "delivery_note": ""}] + real(r))
    f = tmp_path / "T_p001.json"
    f.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(store, "find", lambda i: f)
    monkeypatch.setattr(store, "save", lambda p, r: f.write_text(json.dumps(r, ensure_ascii=False, default=str), encoding="utf-8"))
    e = Estimator()
    m = e.estimate(rec)["material"]
    assert (m["used"], m["picked"], m["yen_per_piece"]) == (["shinx"], "自動", 897)
    r = store.set_material_source("T_p001", "quote", e, supplier="hakudo")
    assert (r["mat_used"], r["mat_picked"], r["material_yen"]) == (["hakudo"], "人", 900)
    r = store.set_material_source("T_p001", "quote", e, supplier="shinx")
    assert (r["mat_used"], r["mat_picked"]) == (["shinx"], "自動") and "material_source" not in json.loads(f.read_text(encoding="utf-8"))["adjust"]
    hk["yen"] = 800                                                                                   # 自動に戻したので、値段が変われば安い方へ
    assert e.estimate(json.loads(f.read_text(encoding="utf-8")))["material"]["used"] == ["hakudo"]
    hk["yen"] = 897
    assert e.estimate(rec)["material"]["used"] == ["hakudo"]                                          # 同じ値段なら白銅
    assert e.estimate({**rec, "adjust": {"material_yen": 5}})["material"]["used"] == []                # 人が入れた材料費が最優先のまま
