"""図面の控え(page_index)。控えから作った一覧が、NAS を全部読んで作った一覧といつも同じになるか(2026-12-22)"""
import json
import os
import random
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

CODE = r'''
import json, os, random, shutil, sys, time
from pathlib import Path
root = Path(os.getcwd()); sys.path.insert(0, str(root / "src"))
from quote import page_index as pi, store
from quote.paths import WORK, DONE
G = json.loads((root / "tests/golden/AB010.json").read_text(encoding="utf-8-sig"))
def rec(pid, dn, st="DONE"):
    r = json.loads(json.dumps(G)); r["id"] = pid; r["header"]["drawing_no"] = dn; r.setdefault("extraction", {})["status"] = st
    r.setdefault("provenance", {})["processed_at"] = "2026-12-%02dT10:00:00" % (1 + int(pid[1:4]) % 28); return r
def put(base, f, k, dn, st="DONE"):
    d = base / f; d.mkdir(parents=True, exist_ok=True); p = d / f"{f}_p{k:03d}.json"
    p.unlink(missing_ok=True)
    p.write_text(json.dumps(rec(p.stem, dn, st), ensure_ascii=False), encoding="utf-8"); return p
def truth():
    out, seen = {}, set()
    for b in (WORK, DONE):
        for p in sorted(b.glob("*/*_p*.json")):
            if p.stem not in seen:
                seen.add(p.stem); r = json.loads(p.read_text(encoding="utf-8-sig")); out[p.stem] = (r["header"]["drawing_no"], "work" if b == WORK else "done", r.get("note"))
    return out
mode = sys.argv[1]
WORK.mkdir(exist_ok=True); DONE.mkdir(exist_ok=True)
if mode == "first":
    for i in range(30): put(DONE, f"C{i:03d}", 1, f"D{i}")
    for i in range(30, 34): put(WORK, f"C{i:03d}", 1, f"D{i}", "TODO")
if mode == "restart":                      # 止まっている間に外で変わった
    put(DONE, "C005", 1, "外で変更"); shutil.rmtree(DONE / "C006"); put(DONE, "C090", 1, "外で追加")
pi.WORK_EVERY = 10**6
pi.start(); pi._ready.wait()
if mode == "restart":
    assert pi.STATS["started_from_disk"] > 20
    time.sleep(1.0); pi.refresh_done()
def check(tag):
    got = {r["id"]: (r["drawing_no"], r["scope"], r.get("note") and None) for r in pi.rows()}
    t = {k: (v[0], v[1], None) for k, v in truth().items()}
    assert got == t, (tag, {k: (got.get(k), t.get(k)) for k in set(got) | set(t) if got.get(k) != t.get(k)})
check("start")
cur = pi.cursor(); view = {r["id"]: r for r in pi.rows()}       # 画面のまね: 差分だけで追いかける
rnd = random.Random(5)
for n in range(150):
    ids = sorted(truth()); i = rnd.choice(ids); p = store.find(i); op = rnd.randrange(8)
    if op == 0:   r = store.load(p); r["header"]["drawing_no"] = f"save{n}"; store.save(p, r)
    elif op == 1:
        st = p.stat(); r = store.load(p); r["header"]["drawing_no"] = f"keep{n}"; store.save(p, r); store.keep_mtime(p, st)
    elif op == 2 and DONE in p.parents: store.request_reanalyze(i, "test")
    elif op == 3 and WORK in p.parents: store._move_page(p)
    elif op == 4: put(WORK, f"C{100+n}", 1, f"new{n}", "TODO"); pi.refresh_work()
    elif op == 5: put(p.parents[1], p.parent.name, 2, f"p2{n}"); (pi.refresh_work if WORK in p.parents else pi.refresh_done)()
    elif op == 6:                                              # 外のプログラムが置き換え(時刻・大きさを同じに戻す)
        st = p.stat(); t = p.read_text(encoding="utf-8"); o = json.loads(t)["header"]["drawing_no"]
        t2 = t.replace(f'"{o}"', '"' + "".join(chr(97 + rnd.randrange(26)) if ord(c) < 128 else c for c in o) + '"')
        x = p.with_suffix(".x"); x.write_text(t2, encoding="utf-8"); time.sleep(0.01); os.replace(x, p); os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
        pi.refresh_done() if DONE in p.parents else (pi.touch(p), pi.seen(p, t2))
    elif op == 7:                                              # フォルダの時刻に出ない上書き → 正本を読んだ時に気づく
        r = json.loads(p.read_text(encoding="utf-8")); r["header"]["drawing_no"] = f"inplace{n}"
        with open(p, "r+", encoding="utf-8") as f: f.seek(0); f.write(json.dumps(r, ensure_ascii=False)); f.truncate()
        store.load(p)
    check((n, op))
    d = pi.delta(cur); cur = d["cursor"]
    for x in d["removed"]: view.pop(x, None)
    for r in d["rows"]: view[r["id"]] = r
    assert view == {r["id"]: r for r in pi.rows()}, (n, op)
assert pi.delta(cur)["rows"] == [] and pi.delta("zzz:5") is None and pi.delta(pi._epoch + ":999999999") is None
got = {p.stem: r["header"]["drawing_no"] for p, r in reversed(store.load_many(store.iter_json("all"), cached=True))}   # 両方にある時は【2】
assert got == {k: v[0] for k, v in truth().items()}
# フォルダの時刻に出ない上書きを、裏の照合が拾う
p = sorted(DONE.glob("*/*_p*.json"))[3]; r = json.loads(p.read_text(encoding="utf-8")); r["header"]["drawing_no"] = "裏の照合"
with open(p, "r+", encoding="utf-8") as f: f.write(json.dumps(r, ensure_ascii=False)); f.truncate()
for _ in range(60): pi._roll_check()
check("roll")
# NAS が切れた: 控えを出し続ける
n0 = len(pi.rows()); os.rename(DONE, str(DONE) + "_x"); os.rename(WORK, str(WORK) + "_x")
pi.BASE = Path("/no/such"); pi.refresh_done(); pi.refresh_work(); assert len(pi.rows()) == n0 and pi.nas_error()
os.rename(str(DONE) + "_x", DONE); os.rename(str(WORK) + "_x", WORK); pi.refresh_done(); assert not pi.nas_error()
pi.write_db(); print("OK", n0)
'''


def test_index_matches_files(tmp_path):
    app = tmp_path / "【6】DATA"
    app.mkdir()
    for n in ("src", "config"):
        shutil.copytree(ROOT / n, app / n, ignore=shutil.ignore_patterns("__pycache__"))
    (app / "tests/golden").mkdir(parents=True)
    shutil.copy(ROOT / "tests/golden/AB010.json", app / "tests/golden/AB010.json")
    (app / "db").mkdir()
    (app / "t.py").write_text(CODE, encoding="utf-8")
    env = {**os.environ, "XDG_CACHE_HOME": str(tmp_path / "cache"), "LOCALAPPDATA": "", "PYTHONIOENCODING": "utf-8", "QUOTE_FORCE_NAS": "1"}
    for mode in ("first", "restart"):
        r = subprocess.run([sys.executable, "t.py", mode], cwd=app, env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)
        assert r.returncode == 0 and "OK" in r.stdout, r.stdout[-1500:] + r.stderr[-3000:]
