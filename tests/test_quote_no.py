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
