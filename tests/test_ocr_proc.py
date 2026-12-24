import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from quote import ocr_proc as op  # noqa: E402

CHILD = """import sys,json,os
for l in sys.stdin:
    q=json.loads(l)
    if q["op"]==%r: os.abort()
    if q["op"]=="err": print(json.dumps({"ok":False,"error":"ValueError: x"}),flush=True); continue
    print(json.dumps({"ok":True,"r":q.get("x")}),flush=True)
"""


@pytest.fixture
def child(tmp_path, monkeypatch):
    def set_(bad):
        (tmp_path / "ocr_child.py").write_text(CHILD % bad)
        monkeypatch.setattr(op, "__file__", str(tmp_path / "ocr_proc.py"))
        monkeypatch.setattr(op, "_S", {"p": None, "q": None, "ok": False, "off": None, "timer": None})
    yield set_
    op._close()


def test_crash_of_one_page_does_not_stop(child):
    child("bad")
    assert op.call("a", x=1) == 1
    with pytest.raises(op.Crash):
        op.call("bad")
    assert op.call("a", x="日本") == "日本"                      # 次の図面は読める
    with pytest.raises(RuntimeError):
        op.call("err")


def test_parts_do_not_work_on_this_pc(child, capsys):
    child("check")
    for _ in range(2):
        with pytest.raises(op.Off):
            op.call("a")
    assert capsys.readouterr().out.count("[!]") == 1            # 知らせは1回だけ


def test_slow(child):
    child("none")
    op.call("a")
    real = op._ask
    assert real({"op": "a", "x": 3}, 5) == 3
