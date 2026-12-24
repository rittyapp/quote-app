import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from quote import quote_no as qn, shinx_web as sx  # noqa: E402

PAGE = """<a>ログアウト</a><form action="/LogOff" id="logoutForm"></form><form action="/SHINXWEB/W004000_mitsumoririreki" id="SearchForm" method="post">
<input name="MitsumoriDate_From" value="2026/01/01"><select name="MitsumoriDate_Range"><option value="のみ">のみ</option></select>
<input name="MitsumoriDate_To" value="2026/01/01"><input name="Order_Row" value="050">
<button type="submit" name="submitButton" value="Search"></button><button type="submit" name="submitButton" value="Order"></button></form>"""


def test_history_only_searches(monkeypatch):
    """履歴は検索だけ。注文・再見積のボタンは送らない"""
    sent = []

    def req(op, url, data=None, headers=None, timeout=40):
        sent.append((url, data))
        return "https://example.invalid/SHINXWEB/W004000_mitsumoririreki", PAGE
    monkeypatch.setattr(sx, "_req", req)
    qn.shinx_history(None, "2026/01/02", "2026/01/03")
    d = dict(sent[1][1])
    assert d["submitButton"] == "Search" and [k for k, _ in sent[1][1]].count("submitButton") == 1
    assert (d["MitsumoriDate_From"], d["MitsumoriDate_To"], d["MitsumoriDate_Range"], d["Order_Row"]) == ("2026/01/02", "2026/01/03", "から", "100")


def _row(i, no, name="Ａ５０５２Ｐ", size="  6.00 X 12.00 X 80.00", qty="1.0000", yen="631.0000", a="  ", b="  "):
    f = {"OrderNo": no, "MitsumoriDate": "2026/01/02 0:00:00", "Zaishitsu": name, "Size": size, "Inzu": qty, "Tanka": yen, "OkyakusamaOrderNo": a, "ShimukesakiOrderNo": b}
    return "".join(f'<input id="x" name="ResultData[{i}].{k}" type="hidden" value="{v}" />' for k, v in f.items())


def _item(at="2026-01-02T10:00:00", notes=None, **k):
    d = {"at": at, "name": "Ａ５０５２Ｐ", "cond": {"size": [6.0, 12.0, 80.0]}, "qty": 1, "unit_price": 631, **k}
    return (None, {**d, "notes": notes} if notes else d)


def test_match():
    rows = qn.shinx_rows(_row(0, "101", a="AA-1  ", b="部品") + _row(1, "102", a="AA-1", b="部品") + _row(2, "103", yen="700.0000") + _row(3, "104", size=" 6.00 X 0.00 X 80.00"))
    assert rows[0]["date"] == "2026-01-02" and rows[0]["size"] == (6.0, 12.0, 80.0) and rows[3]["size"] == (6.0, 80.0)
    assert qn.shinx_match([_item(notes=["AA-1", "部品"])], rows) == {0: "102"}           # 取り直した時は新しい方
    assert qn.shinx_match([_item(unit_price=700)], rows) == {0: "103"}
    assert qn.shinx_match([_item(unit_price=999)], rows) == {}
    old = _item(spec="4F A5052P 6x12x80", unit_price=700); old[1].pop("cond")
    assert qn.shinx_match([old], rows) == {0: "103"}                                    # 条件の控えが無い古い見積
    same = qn.shinx_rows(_row(0, "201") + _row(1, "202"))
    assert qn.shinx_match([_item(at="2026-01-02T11:00:00"), _item(at="2026-01-02T10:00:00")], same) == {0: "202", 1: "201"}
    assert qn.shinx_match([_item()], same) == {}                                        # どちらか分からない → 出さない


def test_hakudo_no():
    from quote import hakudo_web as hw
    assert hw.web_no('var webMitrNo = "W12345678"; if (!webMitrNo) {') == "W12345678"
    assert hw.web_no("var webMitrNo = &quot;W12345678&quot;;") == "W12345678"
    assert hw.web_no("var webMitrNo = null; if (!webMitrNo)") == ""


def test_quiet_start(monkeypatch):
    """更新の後の起動し直しでは画面を開かない。印は1回だけ"""
    from quote import tray
    monkeypatch.setenv(tray.NO_OPEN, "1")
    assert tray.quiet_start() is True and tray.quiet_start() is False
