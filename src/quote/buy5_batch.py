"""【5】仕入れ見積もり フォルダの資料をまとめて読む(2026-12-23 ユーザー指示)

- 「解析する」で、まだ読んでいない資料を1件ずつ読む(新しい資料から)。読み終わった後も、新しい資料が入れば読む
- 「中断する」で、読んでいる途中でもすぐ止まる(途中の1件は、次に始めから読む)
- 中断していても、20:00 を過ぎて だれも使わず 負荷が低ければ自動で再開し、朝 7:00 に止める(中断のまま。次の夜にまた続ける)
- 元の資料は動かさない・変えない(読み方ファイルがある仕入先だけは、今までどおり 取込済\\<仕入先> へ移す)
- 読んだ記録は db/buy5_progress.jsonl。明細が無い資料・図番の合わない行は「要確認」に出さない(古い資料が何千件もあるため)"""
from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

from . import buy_quotes as bq

STATE = bq.DB / "buy5_batch.json"
NIGHT_FROM, NIGHT_TO = 20, 7
FILE_TIMEOUT = 600
OK, NONE, NG = "読取済", "明細なし", "読めませんでした"
_LOCK = threading.RLock()
_S: dict = {"state": "off", "night": False, "at": None, "by": "", "retry_from": ""}
_RUN: dict = {"now": None, "child": None, "secs": [], "loaded": False, "wake": threading.Event()}
_SCAN: dict = {"at": 0.0, "v": None}
_TS = re.compile(r"(20\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})\d{0,3}(?:_\w+)?\.\w+$")


# ───────── 状態 ─────────
def _load() -> dict:
    with _LOCK:
        if not _RUN["loaded"]:
            try:
                d = json.loads(STATE.read_text(encoding="utf-8"))
                _S.update({k: d[k] for k in _S if k in d})
            except (OSError, ValueError):
                pass
            _RUN["loaded"] = True
        return _S


def _set(**kw) -> None:
    with _LOCK:
        _load().update(kw, at=datetime.now().isoformat(timespec="seconds"))
        try:
            STATE.parent.mkdir(parents=True, exist_ok=True)
            STATE.write_text(json.dumps(_S, ensure_ascii=False), encoding="utf-8")
        except OSError as ex:
            print(f"【5】の解析の状態を保存できませんでした(db フォルダの書き込みを確認): {ex}")


def start(by: str = "") -> None:
    _set(state="run", night=False, by=by, retry_from=datetime.now().isoformat(timespec="seconds"))    # 人が押した時は、前に読めなかった物ももう一度
    _RUN["wake"].set()
    print(f"【5】の資料の解析を始めました ← {by}")


def pause(by: str = "", quiet: bool = False) -> None:
    _set(state="pause", night=False, by=by)
    _kill()
    if not quiet:
        print(f"【5】の資料の解析を中断しました ← {by}(20:00 を過ぎて負荷が低ければ自動で再開します)")


# ───────── フォルダの中身 ─────────
def stamp(name: str, path: Optional[Path] = None) -> Optional[str]:
    """資料の日時: ファイル名の受信日時。無ければファイルの更新日時"""
    m = _TS.search(name)
    if m:
        try:
            return datetime(*(int(x) for x in m.groups())).isoformat(timespec="seconds")
        except ValueError:
            pass
    try:
        return datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds") if path else None
    except OSError:
        return None


def _files(d: Path, deep: bool) -> list:
    out = []
    try:
        with os.scandir(d) as it:
            for e in it:
                if e.is_dir():
                    if deep:
                        out += _files(Path(e.path), True)
                elif e.name.lower().endswith((".pdf", ".xlsx", ".xlsm", ".csv")) and not e.name.startswith("~$"):
                    out.append((e.name, Path(e.path)))
    except OSError:
        pass
    return out


def _old_reads() -> set:
    """10月の読み取り(market/records.jsonl)で単価が取れている資料"""
    out = set()
    try:
        for ln in (bq.MARKET / "records.jsonl").read_text(encoding="utf-8-sig").splitlines():
            r = json.loads(ln)
            if r.get("unit_price") and r.get("source_file"):
                out.add(Path(str(r["source_file"]).replace("\\", "/")).name)
    except (OSError, ValueError):
        pass
    return out


def _store_info() -> tuple:
    """(画面から入れた資料を最後に解析した日時, もう読んだ資料の中身の印)。人が直した時刻は数えない"""
    drop, shas = "", set()
    try:
        for ln in bq.STORE.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if r.get("sha"):
                shas.add(r["sha"])
            if r.get("by") in ("PDF・FAX(OCR)", "Excel・CSV"):
                drop = max(drop, str(r.get("at") or ""))
    except OSError:
        pass
    return drop or None, shas


def folder_sig() -> tuple:
    """フォルダと記録の更新時刻。前と同じなら、資料は増えても減ってもいない → 中を読みに行かない(2026-12-24 ユーザー指示)"""
    ds = [bq.BUY]
    for top in (bq.BUY / bq.DONE_DIR_NAME, bq.BUY / bq.IMPORT_DIR_NAME):
        ds.append(top)
        try:
            with os.scandir(top) as it:
                ds += [Path(e.path) for e in it if e.is_dir()]
        except OSError:
            pass

    def mt(p):
        try:
            st = os.stat(p)
            return st.st_mtime_ns, st.st_size
        except OSError:
            return None
    return (*((str(d), (mt(d) or (0,))[0]) for d in sorted(ds)), mt(bq.PROGRESS), mt(bq.STORE), str(_load().get("retry_from") or ""))


def scan(fresh: bool = False) -> dict:
    """フォルダの中身を数える。1分は使い回し、その後もフォルダと記録が変わっていなければ数え直さない(30分に1回は数える)"""
    with _LOCK:
        if not fresh and _SCAN["v"] and time.time() - _SCAN["at"] < 60:
            return _SCAN["v"]
    sig = folder_sig()
    with _LOCK:
        if not fresh and _SCAN["v"] and _SCAN.get("sig") == sig and time.time() - _SCAN.get("full", 0) < 1800:
            _SCAN["at"] = time.time()
            return _SCAN["v"]
    top = _files(bq.BUY, False)
    root = [x for x in top if x[0].lower().endswith(".pdf")]
    done, drop = _files(bq.BUY / bq.DONE_DIR_NAME, True), _files(bq.BUY / bq.IMPORT_DIR_NAME, True)
    pg, old = bq.buy5_progress(), _old_reads()
    drop_last, _RUN["shas"] = _store_info()
    n = {OK: 0, NONE: 0, NG: 0}
    todo = []
    retry = str(_load().get("retry_from") or "")
    for name, p in root:
        st = (pg.get(name) or {}).get("status")
        if st == NG:
            n[NG] += 1
            if str(pg[name].get("at") or "") < retry:
                todo.append((name, p))
        elif st == NONE:
            n[NONE] += 1
        elif st or name in old:
            n[OK] += 1
        else:
            todo.append((name, p))
    ts = sorted(x for x in (stamp(a, b) for a, b in root + done) if x)
    todo.sort(key=lambda x: stamp(*x) or "", reverse=True)              # 新しい資料から
    rels = {Path(p).relative_to(bq.BUY).as_posix() for _, p in top + done + drop}
    v = {"_files": rels, "_fv": hashlib.md5("\n".join(sorted(rels)).encode()).hexdigest()[:12], "total": len(root) + len(done), "todo": len(root) - sum(n.values()), "read": n[OK] + len(done), "none": n[NONE], "ng": n[NG], "oldest": ts[0] if ts else None, "newest": ts[-1] if ts else None,
         "last": max((str(x.get("at") or "") for x in pg.values()), default="") or None, "drop": {"n": len(drop), "last": drop_last}, "_todo": todo}
    with _LOCK:
        _SCAN.update(at=time.time(), full=time.time(), v=v, sig=sig)
    return v


def view(ver: str = "") -> dict:
    """画面用。待たせない(数えるのは裏で1つだけ。それまでは前に数えた値)。画面が持っている物(ver)と同じなら {"same": True} だけ返す"""
    if not _SCAN["v"] or time.time() - _SCAN["at"] >= 60:
        with _LOCK:
            go = not _RUN.get("scan")
            _RUN["scan"] = True
        if go:
            def bg():
                try:
                    scan()
                except Exception as ex:  # noqa: BLE001
                    print(f"[!] 【5】の資料を数える処理で失敗(アプリの修正が必要): {type(ex).__name__}: {ex}")
                finally:
                    _RUN["scan"] = False
            threading.Thread(target=bg, daemon=True).start()
    if not _SCAN["v"]:
        return {"counting": True, "state": _load()["state"]}
    d = status(_SCAN["v"])
    d["v"] = hashlib.md5(json.dumps(d, sort_keys=True, default=str).encode()).hexdigest()[:12]
    return {"same": True, "v": d["v"], "state": d["state"]} if ver == d["v"] else d


def files_now() -> Optional[set]:
    """【5】に今あるファイル。まだ数えていない時は None"""
    return (_SCAN["v"] or {}).get("_files")


def unread(files: set) -> set:
    """まだ読んでいない資料(画面の「解析前」)。files = 明細の行がある資料"""
    now = files_now() or set()
    pg, old, out = bq.buy5_progress(), _old_reads(), set()
    for k in now:
        if not k.lower().endswith(".pdf") or k in files:
            continue
        if "/" not in k:                                                 # 【5】の直下: 読んだ記録が無い物
            if not (pg.get(k) or {}).get("status") and k not in old:
                out.add(k)
        elif k.startswith(bq.IMPORT_DIR_NAME + "/"):                     # 画面から入れた物: 読むと必ず行ができる
            out.add(k)
    return out


def files_ver() -> str:
    """今あるファイルの版(増減した時だけ変わる)"""
    return (_SCAN["v"] or {}).get("_fv") or ""


def status(v: Optional[dict] = None) -> dict:
    s, v = dict(_load()), v or scan()
    sec = sorted(_RUN["secs"][-30:])
    return {**{k: x for k, x in v.items() if k[0] != "_"}, "state": s["state"], "night": s["night"], "at": s["at"], "by": s["by"], "now": _RUN["now"],
            "pg": bq.page_counts(v.get("_files")), "sec": round(sum(sec) / len(sec), 1) if sec else None, "night_from": NIGHT_FROM, "night_to": NIGHT_TO}


# ───────── 負荷 ─────────
def _times() -> tuple:
    if sys.platform == "win32":
        import ctypes
        a = [ctypes.c_ulonglong() for _ in range(3)]
        ctypes.windll.kernel32.GetSystemTimes(*(ctypes.byref(x) for x in a))
        return a[0].value, a[1].value + a[2].value                      # 空き, 全部(カーネルの時間に空きが含まれる)
    f = [int(x) for x in Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:]]
    return f[3] + f[4], sum(f)


def cpu(sec: float = 3.0) -> float:
    """CPU の使用率(%)"""
    i0, t0 = _times()
    time.sleep(sec)
    i1, t1 = _times()
    return round(100 * (1 - (i1 - i0) / max(1, t1 - t0)), 1)


def _is_night(now: Optional[datetime] = None) -> bool:
    h = (now or datetime.now()).hour
    return h >= NIGHT_FROM or h < NIGHT_TO


# ───────── 読む ─────────
def _kill() -> None:
    c = _RUN["child"]
    _RUN["child"] = None
    if c:
        try:
            c["p"].kill()
        except OSError:
            pass


def _ask(q: dict) -> Optional[dict]:
    """別のプログラムに1件頼む。中断された時は None"""
    c = _RUN["child"]
    if not c or c["p"].poll() is not None:
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "AQ_OCR_THREADS": str(max(1, (os.cpu_count() or 2) // 2))}
        flags = (0x40 | 0x08000000) if sys.platform == "win32" else 0            # 優先度「低」・ターミナルを出さない
        p = subprocess.Popen([sys.executable, str(Path(__file__).with_name("buy5_child.py"))], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             text=True, encoding="utf-8", env=env, creationflags=flags)
        c = {"p": p, "q": queue.Queue()}

        def rd(p=p, qq=c["q"]):
            for ln in p.stdout:
                qq.put(ln)
            qq.put(None)
        threading.Thread(target=rd, daemon=True).start()
        with _LOCK:
            if _load()["state"] != "run":
                p.kill()
                return None
            _RUN["child"] = c
    try:
        c["p"].stdin.write(json.dumps(q) + "\n")
        c["p"].stdin.flush()
        ln = c["q"].get(timeout=FILE_TIMEOUT)
    except queue.Empty:
        _kill()
        return {"ok": False, "error": f"{FILE_TIMEOUT // 60}分たっても読み終わらないので止めました"}
    except OSError:
        ln = None
    if ln is None:                                                       # 止められた(中断)か、落ちた
        _kill()
        return None if _load()["state"] != "run" else {"ok": False, "error": "読み取りのプログラムが途中で止まりました"}
    return json.loads(ln)


def _record(r: dict) -> None:
    with bq._LOCK:
        with bq.PROGRESS.open("a", encoding="utf-8") as f:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def read_one(name: str, path: Path, recalc: Callable) -> Optional[dict]:
    """1件読んで記録する。中断された時は None(記録しない)"""
    from . import read_profiles as rp
    at = lambda: datetime.now().isoformat(timespec="seconds")   # noqa: E731
    try:
        sha = bq.file_sha(path.read_bytes())
    except FileNotFoundError:
        return {"status": "無くなった"}
    except OSError as ex:
        r = {"name": name, "at": at(), "status": NG, "error": str(ex)[:200]}
        _record(r)
        return r
    if sha in (_RUN.get("shas") or ()):                                  # 画面から入れた物・別の名前の同じ資料: 2重に入れない
        r = {"name": name, "sha": sha, "at": at(), "status": "取り込み済み(同じ中身)"}
        _record(r)
        return r
    pr = rp.profile_for(name)
    a = _ask({"rel": name, "name": name, "sha": sha, "profile": bool(pr)})
    if a is None:
        return None
    if not a.get("ok"):
        r = {"name": name, "sha": sha, "at": at(), "status": NG, "error": a.get("error")}
        _record(r)
        return r
    if pr:
        return bq.import_buy5_file(path)                                 # 文字はもう読んである
    rows = [{**x, "origin": "buy5", "bulk": True, "src_name": name} for x in a.get("rows") or [] if x.get("unit_price")]
    hit = []
    if rows:
        saved = bq.add_rows([{**x, "id": f"b5:{sha[:12]}:{x.get('page')}:{i}"} for i, x in enumerate(rows, 1)], "【5】取込")
        known = bq.known_drawings()
        hit = [x for x in saved if bq.dno_key(x.get("drawing_no")) in known]
    r = {"name": name, "sha": sha, "at": at(), "status": OK if rows else NONE, "rows": len(rows), "matched": len(hit)}
    _record(r)
    (_RUN.get("shas") or set()).add(sha)
    if hit:
        recalc(bq.pages_for(hit))
    return r


def _step(recalc: Callable, others_busy: Callable, quiet: Callable) -> float:
    """1回分。次までの待ち秒を返す"""
    s = _load()
    if s["state"] == "pause" and _is_night() and quiet() and cpu() < 40:
        if scan(True)["_todo"]:
            _set(state="run", night=True, by="夜間の自動再開")
            print("【5】の資料の解析を再開しました(夜間・負荷が低い)")
        else:
            return 600
    if s["state"] != "run":
        return 60
    if s["night"] and not _is_night():
        pause("朝になったので自動で中断", True)
        print(f"【5】の資料の解析を中断しました(朝 {NIGHT_TO}:00。今夜 {NIGHT_FROM}:00 を過ぎたら続けます)")
        return 60
    if others_busy():                                                    # 画面から入れた資料を先に読む
        return 5
    v = scan()
    if not v["_todo"]:
        _kill()                                                          # 読む物が無い間はメモリを使わない
        v = scan(True)
        if not v["_todo"]:
            return 300
    name, path = v["_todo"].pop(0)
    _RUN["now"], t = name, time.time()
    try:
        r = read_one(name, path, recalc)
    finally:
        _RUN["now"] = None
    if r is None:
        _SCAN.update(at=0.0, full=0.0)
        return 0.5
    _RUN["secs"] = (_RUN["secs"] + [time.time() - t])[-30:]
    with _LOCK:                                                          # 数は、読むたびに直す(フォルダは1分に1回だけ見る)
        if r["status"] == NG:
            v["ng"] += 1
        elif r["status"] == NONE:
            v["none"] += 1
        else:
            v["read"] += 1
        v["todo"] = max(0, v["todo"] - 1)
        v["last"] = r.get("at") or v["last"]
    if r["status"] == NG:
        print(f"【5】の資料を読めませんでした(資料を開いて確認): {name}: {r.get('error')}")
    return 0.5


_CUT = re.compile(r"(?:HP-N|-T\d|[P\s-]H)$")                            # 前の版が、記号の後ろの数字2桁を消した品名(T651 → T6 など)


def _redo_docs() -> dict:
    """読み方が決まっている仕入先なのに、前の版で読んだままの資料 → その行"""
    from . import read_profiles as rp
    names = {bq.nk(p["name"]) for p in rp.profiles()}
    docs: dict = {}
    for r in bq.all_quotes():
        if r.get("origin") != "market" and r.get("file") and str(r["file"]).lower().endswith(".pdf") and names & {bq.nk(r.get("supplier")), bq.nk(r.get("supplier_raw"))}:
            docs.setdefault(r["file"], []).append(r)
    old = (datetime.now() - timedelta(days=365)).isoformat()             # 専用の読み方を通っていなかった資料は、1年より古ければ直さない(ユーザー指示)
    return {f: rs for f, rs in docs.items() if any((r.get("rv") or 0) < bq.RV and not r.get("ignored")
                                                   and (_CUT.search(str(r.get("name") or "")) if r.get("profile") else (stamp(Path(f).name) or "9") >= old) for r in rs)}


def _merge(old: list, new: list) -> list:
    """読み直した行を、前の行に重ねる。同じページ・同じ単価・同じ数量を同じ行とみなす。人が入れた欄は変えない"""
    left, out, num = list(old), [], bq._num
    for i, n in enumerate(new, 1):
        same = [r for r in left if (r.get("page") or 1) == n["page"] and num(r.get("unit_price")) == num(n.get("unit_price"))]
        o = next((r for r in same if num(r.get("qty")) == num(n.get("qty"))), None) or next(iter(same), None)
        if o:
            left.remove(o)
            hf = o.get("human_fields") or []
            out.append({"id": o["id"], **{k: v for k, v in n.items() if k not in hf}, **({"supplier_raw": o.get("supplier_raw")} if "supplier" in hf else {})})
        else:
            m = old[0]
            out.append({**n, "id": f"{m['id'].rsplit(':', 2)[0]}:{n['page']}:r{i}", **{k: m[k] for k in ("origin", "bulk", "src_name") if m.get(k) is not None}})
    pages = {p for p in {n["page"] for n in new} if sum(n["page"] == p for n in new) >= sum((r.get("page") or 1) == p for r in old)}
    for r in left:                                                       # 読み直しに無い行: 人が触っていない時だけ消す
        gone = (r.get("page") or 1) in pages and not r.get("human_fields") and not r.get("ignored")
        out.append({"id": r["id"], "deleted": True} if gone else {"id": r["id"], "rv": bq.RV})
    return out


def redo(recalc: Callable) -> tuple:
    """前の版で読んだ資料を、今の読み方で1回だけ読み直す(2026-12-24)。(資料の数, 行の数)"""
    from . import ocr_proc, read_profiles as rp
    import fitz
    docs = _redo_docs()
    nd = nr = 0
    for f, old in docs.items():
        path, name = bq.BUY / f, old[0].get("src_name") or Path(f).name
        try:
            with fitz.open(path) as d:
                n = d.page_count
            pr = rp.profile_for(name)
            if pr and all(rp.cache_path(name, p).exists() for p in range(1, n + 1)):      # OCR の控えがある: 読み方だけやり直す
                new = []
                for p in range(1, n + 1):
                    hd, items = rp.read_page(rp.ocr_page(path, p, name), pr)
                    new += [{**x, "file": f, "date": old[0].get("date")} for x in bq._profile_rows(items, hd, pr, p)]
            else:
                new = ocr_proc.call("buy", timeout=1800, rel=f, sup="", date="", name=name, sha=old[0].get("sha") or "")
        except ocr_proc.Off:
            break
        except Exception as ex:  # noqa: BLE001
            print(f"仕入先の資料を読み直せないので、前の値のままにします: {f}: {type(ex).__name__}: {ex}")
            new = []
        rows = _merge(old, [x for x in new if x.get("unit_price") and x.get("profile")])
        saved = bq.add_rows(rows, "読み直し")
        nd, nr = nd + 1, nr + sum(1 for r in rows if "unit_price" in r)
        hit = [r for r in saved if r.get("drawing_no")]
        if hit:
            recalc(bq.pages_for(hit))
    if nd:
        print(f"仕入先の資料 {nd} 件・{nr} 行を、決まった読み方で読み直しました(材質・サイズ・品名)")
    return nd, nr


def loop(recalc: Callable, others_busy: Callable, quiet: Callable) -> None:
    time.sleep(90)
    try:
        redo(recalc)
    except Exception as ex:  # noqa: BLE001
        print(f"[!] 仕入先の資料の読み直しで失敗(アプリの修正が必要): {type(ex).__name__}: {ex}")
    while True:
        try:
            w = _step(recalc, others_busy, quiet)
        except Exception as ex:  # noqa: BLE001
            print(f"[!] 【5】の資料の解析で失敗(アプリの修正が必要): {type(ex).__name__}: {ex}")
            w = 300
        _RUN["wake"].wait(w)
        _RUN["wake"].clear()
