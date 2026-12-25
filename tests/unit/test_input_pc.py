"""どの PC から入れたか・自分の図面のみ(2026-12-25)"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import access_log as al, ingest, input_pc as ip, server_id  # noqa: E402

fitz = pytest.importorskip("fitz")


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(ip, "FILE", tmp_path / "input_pc.json"); monkeypatch.setattr(ip, "INBOX", tmp_path / "in")
    ip._S.update(mt=None, d=None)
    monkeypatch.setattr(ingest, "DONE_SRC", tmp_path / "src"); monkeypatch.setattr(al, "KNOWN", tmp_path / "known.json"); monkeypatch.setattr(al, "LOG_DIR", tmp_path / "log")
    monkeypatch.setattr(al, "_known", {}); monkeypatch.setattr(al, "_known_loaded", [True]); monkeypatch.setattr(al, "_names", {"127.0.0.1": "SRV(このPC)", "10.0.0.5": "PC-A"})
    (tmp_path / "in").mkdir(); (tmp_path / "work").mkdir()


def pdf(p, text="A"):
    d = fitz.open(); d.new_page().insert_text((50, 50), text); d.save(str(p)); d.close()
    return p


def test_pc_follows_pdf_zip_and_second_person(tmp_path):
    import zipfile
    box, work = tmp_path / "in", tmp_path / "work"
    ip.waiting(pdf(box / "a.pdf"), ip.key("10.0.0.5", False))
    with zipfile.ZipFile(box / "z.zip", "w") as z:
        z.write(pdf(tmp_path / "b.pdf", "B"), "案件/b.pdf")
    ip.waiting(box / "z.zip", ip.key("10.0.0.9", True))
    pdf(box / "direct.pdf", "C")                                              # フォルダに直接置いた物
    made = ingest.ingest_all(box, work)
    m = {k: [x[0] for x in v] for k, v in ip.view("x")["map"].items()}
    got = {json.loads(j.read_text(encoding="utf-8"))["source"]["pdf"]: (m.get(j.stem.rsplit("_p", 1)[0]), json.loads(j.read_text(encoding="utf-8"))["provenance"].get("input_pc")) for j in made}
    assert got == {"a.pdf": (["PC-A"], "PC-A"), "b.pdf": (["SRV(このPC)"], "SRV(このPC)"), "direct.pdf": (None, None)}
    assert not [k for k in ip._load()["wait"] if k.endswith(".pdf")]
    ip.waiting(pdf(box / "a.pdf"), "PC-B")
    (box / "a.pdf").write_bytes(next(work.glob("a_*/_original/a.pdf")).read_bytes())      # 同じ中身を別の人も入れた
    assert not ingest.ingest_all(box, work)
    assert [x[0] for x in ip.view("x")["map"][next(d.name for d in work.iterdir() if d.name.startswith("a_"))]] == ["PC-A", "PC-B"]


def test_name_is_looked_up_when_shown():
    al._known.update({"PC-A": {"pc": "PC-A", "ip": "10.0.0.5", "user": "設計"}, "PC-B": {"pc": "PC-B", "ip": "10.0.0.6"}})
    assert ip.view("PC-A")["names"] == {"PC-A": "設計"}
    al.set_user("PC-A", "検査")
    assert ip.view("PC-A")["names"] == {"PC-A": "検査"} and ip.view("PC-A")["me"] == "PC-A"


def test_fill_from_log_once(tmp_path):
    al.LOG_DIR.mkdir()
    ln = lambda **k: json.dumps({"event": "op", "path": "/api/upload", "code": 200, **k}, ensure_ascii=False)
    (al.LOG_DIR / "2026-12-24.jsonl").write_text("\n".join([ln(ip="10.0.0.5", pc="PC-A", detail="x-1.pdf", at="2026-12-24T18:24:24"), ln(ip="10.0.0.1", pc="host", detail="y.pdf", at="2026-12-24T18:24:24"),
                                                          ln(ip="10.0.0.5", pc="PC-A", detail="old.pdf", at="2026-12-24T18:24:24")]), encoding="utf-8")
    stems = {"x-1_7399": "2026-12-24T18:25:00", "y_7399": "2026-12-24T18:25:00", "old_7399": "2026-11-01T09:00:00", "x-12_7399": "2026-12-24T18:25:00"}
    assert ip.fill_from_log(stems, lambda a: a == "10.0.0.1") == 2
    assert ip.view("")["map"] == {"x-1_7399": [["PC-A", "2026-12-24T18:25:00"]], "y_7399": [["SRV(このPC)", "2026-12-24T18:25:00"]]} and ip.fill_from_log(stems, lambda a: False) == 0
