"""決めたフォルダを30分ごとに見て、新しい資料を 【5】仕入れ見積もり へコピーする(2026-12-24 ユーザー指示)

- 元のフォルダは読むだけ(消さない・動かさない・名前を変えない)
- 重複しない工夫: 1) 前に見た物(場所・大きさ・更新時刻)は開かない  2) 【5】(取込・取込済も)に同じ名前・同じ大きさがあれば同じ物
  3) 名前が違っても、大きさが同じ物とは中身(sha256)を比べる。読んだ記録・画面から入れた物の中身とも比べる
  4) 同じ名前で中身が違う時だけ _2 を付けて置く。一度コピーした物は、【5】から消しても もうコピーしない
- 書きかけの物(1分以内に変わった・PDF が最後まで無い)は、次の回に回す
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import buy_quotes as bq

CONF, SEEN = bq.DB / "buy_watch.json", bq.DB / "buy_watch_seen.jsonl"
EVERY = 1800
KINDS = (".pdf", ".tif", ".tiff")
AUTO_MAX = 30                                   # これ以下なら、夜を待たずにすぐ読む
_LOCK = threading.Lock()
_WAKE = threading.Event()
_S: dict = {"busy": False, "seen": None, "fail": {}, "next": None}
_DEF: dict = {"on": False, "folders": [], "last": None}
MAX_FOLDERS = 20


def conf() -> dict:
    """{"on", "folders": [{"folder", "sub", "since"}], "last"}"""
    try:
        c = {**_DEF, **json.loads(CONF.read_text(encoding="utf-8"))}
    except (OSError, ValueError):
        return {**_DEF, "folders": []}
    old = c.pop("folder", None), bool(c.pop("sub", True)), c.pop("since", "") or ""        # 前の版は1つだけだった
    if old[0] and not c["folders"]:
        c.update(folders=[dict(zip(("folder", "sub", "since"), old))], last=None)
    return c


def _save(c: dict) -> None:
    CONF.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONF.with_suffix(".tmp")
    tmp.write_text(json.dumps(c, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, CONF)


def check(folder: str) -> Path:
    """使えるフォルダか。だめなら人に見せる理由で ValueError"""
    s = str(folder or "").strip().strip('"')
    if not s:
        raise ValueError("フォルダを選んでください")
    p = Path(s)
    if not p.is_dir():
        raise ValueError(f"フォルダが開けません: {s}(場所と接続を確かめてください)")
    a, b = p.resolve(), bq.BUY.resolve()
    if a == b or a in b.parents or b in a.parents:
        raise ValueError("【5】仕入れ見積もり 自身や、それを含むフォルダは選べません")
    return p


def set_conf(b: dict) -> dict:
    c = conf()
    on, fs, seen = bool(b.get("on", c["on"])), [], set()
    for x in b.get("folders", c["folders"]):
        f = str(x.get("folder") or "").strip().strip('"')
        if not f or os.path.normcase(os.path.normpath(f)) in seen:              # 空の行・同じフォルダは1つに
            continue
        seen.add(os.path.normcase(os.path.normpath(f)))
        since = str(x.get("since") or "")
        if since:
            datetime.strptime(since, "%Y-%m-%d")
        if on:
            check(f)
        fs.append({"folder": f, "sub": bool(x.get("sub", True)), "since": since})
    if len(fs) > MAX_FOLDERS:
        raise ValueError(f"登録できるフォルダは {MAX_FOLDERS} 個までです")
    if on and not fs:
        raise ValueError("フォルダを1つ以上入れてください")
    if [f["folder"] for f in fs] != [f["folder"] for f in c["folders"]]:
        c["last"] = None
    c.update(on=on, folders=fs)
    _save(c)
    if on:
        now()
    return view()


def now() -> None:
    _WAKE.set()


def view() -> dict:
    return {**conf(), "busy": _S["busy"], "next": _S["next"], "every": EVERY // 60}


# ───────── コピー ─────────
def _seen() -> dict:
    if _S["seen"] is None:
        out = {}
        try:
            for ln in SEEN.read_text(encoding="utf-8").splitlines():
                try:
                    r = json.loads(ln)
                    out[r["f"]] = (r["n"], r["t"])
                except (ValueError, KeyError):
                    continue
        except OSError:
            pass
        _S["seen"] = out
    return _S["seen"]


def _walk(d: Path, deep: bool) -> list:
    """[(場所, 大きさ, 更新時刻)]。一番上のフォルダが読めない時は OSError"""
    out = []
    with os.scandir(d) as it:
        for e in it:
            try:
                if e.is_dir():
                    if deep:
                        out += _walk(Path(e.path), True)
                elif e.name.lower().endswith(KINDS) and not e.name.startswith(("~", ".")):
                    st = e.stat()
                    out.append((Path(e.path), st.st_size, st.st_mtime))
            except OSError:
                continue
    return out


def run_once(c: dict, at: Optional[float] = None) -> dict:
    """1つのフォルダの1回分。c = {"folder", "sub", "since"}。{"new": コピーした数, "same": もうあった数, "old": 指定の日より古い数, "wait": 書きかけの数}"""
    from . import buy5_batch as b5
    src = check(c["folder"])
    at = at or time.time()
    seen, r = _seen(), {"new": 0, "same": 0, "old": 0, "wait": 0, "total": 0}
    todo = []
    for p, n, t in _walk(src, c["sub"]):
        r["total"] += 1
        if seen.get(str(p)) == (n, int(t)):
            r["same"] += 1
        elif c["since"] and (b5.stamp(p.name) or datetime.fromtimestamp(t).isoformat())[:10] < c["since"]:
            r["old"] += 1                                               # 覚えない(日付を変えたら、次の回に入る)
        elif not n or 0 <= at - t < 60:
            r["wait"] += 1
        else:
            todo.append((p, n, t))
    if not todo:
        return r
    names, sizes = {}, {}
    for p, n, _ in _walk(bq.BUY, True):
        names.setdefault((p.name.lower(), n), p)
        sizes.setdefault(n, []).append(p)
    shas = b5._store_info()[1] | {x.get("sha") for x in bq.buy5_progress().values()} - {None}
    hashed: dict = {}
    SEEN.parent.mkdir(parents=True, exist_ok=True)
    with SEEN.open("a", encoding="utf-8") as log:
        for p, n, t in sorted(todo, key=lambda x: x[2]):
            same = (p.name.lower(), n) in names
            if not same:
                try:
                    data = p.read_bytes()
                except OSError:                                          # 使用中
                    r["wait"] += 1
                    continue
                pdf = p.suffix.lower() == ".pdf"
                if len(data) != n or (pdf and (not data.startswith(b"%PDF") or b"%%EOF" not in data[-2048:])):
                    r["wait"] += 1
                    continue
                sha = bq.file_sha(data)
                for q in sizes.get(n, []):
                    if q not in hashed:
                        try:
                            hashed[q] = bq.file_sha(q.read_bytes())
                        except OSError:
                            hashed[q] = ""
                    shas.add(hashed[q])
                same = sha in shas
                if not same:
                    if not pdf:                                          # FAX の TIFF は PDF にして置く
                        from .to_pdf import safe_bytes
                        try:
                            data = safe_bytes(data, p.suffix)
                        except Exception:  # noqa: BLE001
                            r["wait"] += 1
                            continue
                    dst, i = bq.BUY / (p.stem + ".pdf"), 2
                    while dst.exists():
                        dst, i = bq.BUY / f"{p.stem}_{i}.pdf", i + 1
                    tmp = dst.with_name(dst.name + ".part")
                    tmp.write_bytes(data)
                    os.utime(tmp, (t, t))                                # 資料の日時が、コピーした日時に変わらないように
                    os.replace(tmp, dst)
                    shas.add(sha)
                    names[(p.name.lower(), n)] = dst
            r["same" if same else "new"] += 1
            seen[str(p)] = (n, int(t))
            log.write(json.dumps({"f": str(p), "n": n, "t": int(t)}, ensure_ascii=False) + "\n")
    return r


def _after(n: int) -> None:
    """コピーした資料の解析。少しならすぐ、多い時は夜(人が中断を押している時は、そのまま)"""
    from . import buy5_batch as b5, buy_draw
    buy_draw.wake()
    s, v = dict(b5._load()), b5.scan(True)
    auto = s["state"] == "off" or (s["state"] == "pause" and str(s["by"]).startswith("朝になった"))
    if auto and v["todo"] <= AUTO_MAX:
        b5.start("フォルダの監視")
    elif s["state"] == "off":
        print(f"新しい資料が {v['todo']} 件あります。仕入先FAX一括解析の「解析する」を押すと読みます")
    else:
        b5._RUN["wake"].set()


def tick() -> None:
    with _LOCK:
        c = conf()
        if not c["on"]:
            return
        _S["busy"], out = True, []
        try:
            for x in c["folders"]:                                       # 1つが開けなくても、ほかは続ける
                f = x["folder"]
                try:
                    r = run_once(x)
                    _S["fail"].pop(f, None)
                except Exception as ex:  # noqa: BLE001
                    r = {"error": str(ex) if isinstance(ex, ValueError) else f"{type(ex).__name__}: {ex}"}
                    _S["fail"][f] = _S["fail"].get(f, 0) + 1
                    if _S["fail"][f] == 2:                               # 1回だけの通信切れでは出さない。続いた時に1回だけ
                        print(f"監視しているフォルダを読めません(人の確認が必要): {r['error']}")
                out.append({"folder": f, **r})
            n = sum(r.get("new", 0) for r in out)
            if n:
                print(f"監視しているフォルダから、新しい資料を {n} 件コピーしました")
                _after(n)
        finally:
            _S["busy"] = False
        c = conf()                                                       # 見ている間に設定が変わっていても消さない
        c["last"] = {"at": datetime.now().isoformat(timespec="seconds"), "folders": out}
        _save(c)


def loop() -> None:
    time.sleep(120)
    while True:
        try:
            tick()
        except Exception as ex:  # noqa: BLE001
            print(f"[!] フォルダの監視で失敗(アプリの修正が必要): {type(ex).__name__}: {ex}")
        _S["next"] = datetime.fromtimestamp(time.time() + EVERY).isoformat(timespec="seconds")
        _WAKE.wait(EVERY)
        _WAKE.clear()
