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


def test_app_prepares_parts_by_itself(child, monkeypatch, capsys, tmp_path):
    """部品が足りない PC: アプリが自分で用意して、もう一度試す。知らせ([!])は出さない"""
    from quote import vc_fix
    child("check")
    monkeypatch.setattr(vc_fix, "WIN", True)
    monkeypatch.setattr(vc_fix, "drop", lambda: None)

    def private():
        (tmp_path / "ocr_child.py").write_text(CHILD % "none")
        return ""
    monkeypatch.setattr(vc_fix, "private", private)
    monkeypatch.setattr(op, "_keep_fault", lambda w: None)
    assert op.call("a", x=5) == 5 and op.state()["off"] is None
    assert "[!]" not in capsys.readouterr().out


def test_button(child, monkeypatch, capsys, tmp_path):
    from quote import vc_fix
    child("check")
    monkeypatch.setattr(op, "_keep_fault", lambda w: None)
    with pytest.raises(op.Off):
        op.call("a")
    monkeypatch.setattr(vc_fix, "official", lambda: {"ok": False, "message": "押されなかった"})
    assert op.fix()["ok"] is False and op.state()["off"]
    (tmp_path / "ocr_child.py").write_text(CHILD % "none")
    monkeypatch.setattr(vc_fix, "official", lambda: {"ok": True, "message": "入れました"})
    assert op.fix()["ok"] and op.call("a", x=7) == 7            # 見積アプリを起動し直さなくても続きから


def test_pick_only_needed_files(tmp_path):
    import zipfile
    from quote import vc_fix
    with zipfile.ZipFile(tmp_path / "a.whl", "w") as z:
        for n in ("x.data/data/msvcp140.dll", "x.data/data/Scripts/msvcp140.dll", "x.data/data/evil.dll", "x.data/data/../../msvcp140_1.dll", "x/a.py"):
            z.writestr(n, b"1")
    (tmp_path / "o").mkdir()
    assert sorted(p.name for p in vc_fix.pick(tmp_path / "a.whl", tmp_path / "o")) == ["msvcp140.dll", "msvcp140_1.dll"]
    assert sorted(p.name for p in (tmp_path / "o").iterdir()) == ["msvcp140.dll", "msvcp140_1.dll"]
