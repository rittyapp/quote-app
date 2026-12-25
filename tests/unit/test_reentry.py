"""同じ図面をもう一度入れた時: 保存を増やさない・前の結果を出す・過去ログ/解析不可/削除の後でも必ず使える(2026-12-25)。
作り物の場所(別のフォルダへ写したアプリ)で、本物の取り込み → 片付け → 再入力を通す"""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("fitz")
ROOT = Path(__file__).resolve().parents[2]
HEAD = '''
import sys, json, shutil
from pathlib import Path
sys.path.insert(0, "src")
import fitz
from quote import paths, store, archive, ingest, input_pc as ip, reentry, reuse
from quote.estimate import Estimator
for d in (paths.INBOX, paths.WORK, paths.DONE): d.mkdir(parents=True, exist_ok=True)
S = Path("s"); S.mkdir()
def pdf(name, pages=1):
    d = fitz.open()
    for i in range(pages): 
        g = d.new_page(); g.insert_text((50, 50), f"{name} {i}"); k = sum(map(ord, name)) * 7 % 300 + 40 * i; g.draw_rect(fitz.Rect(60, 90, 100 + k, 160 + k), fill=(0, 0, 0))
    d.save(str(S / name)); d.close()
def send(name, pc, sub=""):
    t = paths.INBOX / sub; t.mkdir(parents=True, exist_ok=True)
    shutil.copy2(S / name, t / name); ip.waiting(t / name, pc)
    made = ingest.ingest_all()
    assert not (t / name).exists()
    return made
def recs(): return [store.load(p) for p in store.iter_json("all")]
def folders(): return sorted(p.name for b in (paths.WORK, paths.DONE, paths.ARCHIVE) if b.exists() for p in b.iterdir() if p.is_dir() and p.name[0] != "_")
def analyze(i, days=0):
    p = store.find(i); r = store.load(p)
    r["extraction"].update(status="DONE", by="test"); r["page_kind"] = "drawing"; r["quote_target"] = True
    r["header"].update(drawing_no="T-1", quantity=2); r["material"]["grade"] = "SS400"
    r["dimensions"]["finished_sizes"] = [10, 20, 30]; r["process_main"] = "milling"
    if days:
        from datetime import datetime, timedelta
        t = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
        r["provenance"].update(input_at=t, processed_at=t); r["extraction"]["at"] = t
    r = Estimator().apply(r)
    if days: r["estimate"]["computed_at"] = t
    store.save(p, r); store.move_done_folders()
    return store.find(i)
def bulk(i, st, pc):
    r = store.bulk_edit([i], {}, st); assert r["done"] == [i], r
    ip.act(r["done"], st, pc)
def size(): return sum(f.stat().st_size for b in (paths.WORK, paths.DONE, paths.ARCHIVE, paths.DATA.parent) if b.exists() for f in b.rglob("*.p[dn][fg]"))
'''


@pytest.fixture
def run(tmp_path):
    d = tmp_path / "【6】DATA"
    d.mkdir()
    for k in ("src", "config", "rules", "schema", "schemas", "prompts"):
        if (ROOT / k).is_dir():
            shutil.copytree(ROOT / k, d / k, ignore=shutil.ignore_patterns("__pycache__"))

    def go(body):
        (d / "t.py").write_text(HEAD + body, encoding="utf-8")
        r = subprocess.run([sys.executable, "-W", "ignore", "t.py"], cwd=d, capture_output=True, text=True, timeout=110)
        assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-2500:]
        assert "Traceback" not in r.stdout + r.stderr
        return r.stdout
    return go


def test_second_person_no_copy(run):
    run('''
pdf("a.pdf", 2)
i = send("a.pdf", "PC-A")[0].stem
n = size()
assert send("a.pdf", "PC-B") == [] and len(folders()) == 1 and size() == n          # 解析待ちの間
analyze(i); analyze(i[:-1] + "2"); y = store.load(store.find(i))["estimate"]["unit_price"]
S2 = S / "b.pdf"; shutil.copy2(S / "a.pdf", S2)                                       # 名前が違っても中身が同じ
assert send("b.pdf", "PC-B") == [] and len(folders()) == 1
m = ip.view("PC-B")["map"]; assert [[x[0] for x in v] for v in m.values()] == [["PC-A", "PC-B", "PC-B"]] and all(x[1] for v in m.values() for x in v)
assert store.load(store.find(i))["estimate"]["unit_price"] == y and reentry.AGAIN[0]["state"] == "DONE"
assert len(send("a.pdf", "PC-B", "案件X")) == 2                                       # 案件のフォルダを分けた物は別の図面
''')


def test_archive_and_skip_come_back(run):
    run('''
pdf("a.pdf"); i = send("a.pdf", "PC-A")[0].stem; analyze(i); y = store.load(store.find(i))["estimate"]["unit_price"]
bulk(i, "ARCHIVE", "PC-A"); assert paths.ARCHIVE in store.find(i).parents
assert send("a.pdf", "PC-B") == [] and paths.DONE in store.find(i).parents
assert ip.view("PC-B")["shelf"] == {i: {"as": "archive", "who": ["PC-A"]}} and store.load(store.find(i))["estimate"]["unit_price"] == y
send("a.pdf", "PC-A"); assert ip.view("PC-A")["shelf"] == {}                            # 片付けた本人がまた入れた
bulk(i, "SKIP", "PC-A"); send("a.pdf", "PC-B")
r = store.load(store.find(i)); assert archive._state(store.find(i), r) == "ANALYZED" and r["estimate"]["unit_price"] == y
assert ip.view("PC-B")["shelf"][i]["as"] == "SKIP"
pdf("n.pdf"); j = send("n.pdf", "PC-A")[0].stem                                        # 一度も解析しないで SKIP
bulk(j, "SKIP", "PC-A"); store.move_done_folders()
woke = send("n.pdf", "PC-A"); assert [p.stem for p in woke] == [j] and paths.WORK in store.find(j).parents
assert store.load(store.find(j))["extraction"]["status"] == "TODO" and len(folders()) == 2
''')


def test_never_blocked_after_delete_or_missing_files(run):
    run('''
pdf("a.pdf"); i = send("a.pdf", "PC-A")[0].stem; analyze(i)
bulk(i, "SKIP", "PC-A"); bulk(i, "DELETE", "PC-A")
k = send("a.pdf", "PC-A"); assert len(k) == 1 and paths.WORK in k[0].parents                 # 削除した図面 → 新しく入る
k = k[0].stem; k0 = store.find(k); k0.with_suffix(".pdf").unlink()                          # 記録だけ残っている
q = send("a.pdf", "PC-A"); assert [p.stem for p in q] == [k] and k0.with_suffix(".pdf").exists()    # 図面を作り直して使える
shutil.rmtree(k0.parent)                                        # フォルダごと無い
from quote import page_index
q = send("a.pdf", "PC-A"); assert len(q) == 1 and q[0].exists()
''')


def test_old_result_is_new_drawing_without_ai(run):
    run('''
pdf("a.pdf"); i = send("a.pdf", "PC-A")[0].stem; analyze(i, 40)
k = send("a.pdf", "PC-B"); assert [p.stem[-4:] for p in k] == ["p001"] and k[0].stem != i      # 30日より前 → 前の図面はそのまま、新しく入る
reuse.apply(k); r = store.load(store.find(k[0].stem)); assert r["reuse"]["from"] == i and r["extraction"]["status"] == "DONE"
assert store.load(store.find(i))["provenance"]["input_at"] < r["provenance"]["input_at"]
''')
