r"""図面 JSON の「控え」(2026-12-22 ユーザー指示: 一覧の読み込みを速く)。見積アプリ(サーバー)の中だけで使う。

なぜ: 実測で【3】(691フォルダ・836件)の一覧だけで約17秒、JSON は1件 約0.06秒。それを一覧・自動の再計算の点検(2分ごと)・白銅の集計・
      購入品・類似図面…がそれぞれ全件読み直していて、NAS がいつも混んでいた。

しくみ(検索エンジン・git・メールの同期と同じ、よく使われている方法):
  1. 図面 JSON の文字と一覧の行を、メモリとサーバー PC のディスク(%LOCALAPPDATA%\自動見積もり\)に控える。起動直後もすぐ出せる
  2. 動くデータと動かないデータで見方を変える
       【2】見積もり中   … 毎回フォルダを見る(解析AIが書き換えるため)
       【3】見積もり済み … 親フォルダの一覧を1回取るだけ。更新時刻が変わったフォルダの中だけ見る
  3. アプリ自身の保存・移動は、その場で控えに反映する(NAS を読み直さない)
  4. フォルダの更新時刻に出ない書き換え(手で上書きなど)のため、【3】も裏で少しずつ全部を照合する
  5. 行が変わった時だけ番号(版)を進める。画面は「前に受け取った番号」を送り、変わった行だけ受け取る

正本は今までどおり NAS の JSON。控えは消してもよい(次の起動で作り直す)。
読んで書き直す処理(保存)は必ず store.load() で正本を読む。控えは「読むだけ」の処理に使う(store.load_many(..., cached=True))。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Iterable, Optional

from . import fresh, local_cache
from .paths import BASE, CONFIG, DONE, WORK

SCHEMA = "1"
THREADS = 6                       # NAS に同時に頼む数(多すぎると小さい NAS は逆に遅くなる)
WORK_EVERY, DONE_EVERY = 10, 20   # 裏で見る間隔(秒)
ROLL_FOLDERS = 3                  # 裏の照合: WORK_EVERY ごとに【3】のフォルダをいくつ見るか
REREAD_SEC = 6 * 3600             # 更新時刻が同じでも、これより前に読んだ物は照合の時に中身も読み直す
_PAGE = re.compile(r"_p.*\.json$", re.I)
_DIR = {"W": WORK, "D": DONE}


class Page:
    __slots__ = ("path", "sig", "text", "row", "user_cust", "read_at")

    def __init__(self, path, sig, text, row=None, user_cust=False, read_at=0.0):
        self.path, self.sig, self.text, self.row, self.user_cust, self.read_at = path, sig, text, row, user_cust, read_at


_on = False
_ready = threading.Event()
_lock = threading.RLock()             # 控えの読み書き(この中で NAS を読まない)
_work_at = [0.0]                     # 最後に【2】を見始めた時刻
_work_lock = threading.Lock()         # 同じフォルダ群を同時に何本も見に行かない
_done_lock = threading.Lock()
_flush_lock = threading.Lock()
_folders: dict = {}                   # (W|D, フォルダ名) -> {ファイル名: Page}
_fmt: dict = {}                       # (W|D, フォルダ名) -> フォルダの更新時刻(控えた時)
_gen: dict = {}                       # (W|D, フォルダ名) -> 書き換えの回数(読んでいる間に保存されたら、読んだ方を捨てる)
_pending: set = set()                 # すぐ見直すフォルダ
_pub: dict = {}                       # ページID -> [版, 行, 行の JSON]
_gone: dict = {}                      # 消えたページID -> 版
_ver = 0
_epoch = ""
_dirty = True
_deps = None
_dbdirty: set = set()                 # ディスクの控えに書くフォルダ
_pubdirty: set = set()
_db: Optional[sqlite3.Connection] = None
_dblock = threading.Lock()
_pool: Optional[ThreadPoolExecutor] = None
_build = {"done": 0, "total": 0}
_nas_error = ""
_roll: list = []
_full = {"ver": None, "data": b""}
STATS = {"reads": 0, "folder_scans": 0, "started_from_disk": 0, "ready_sec": None, "last_done_sec": None, "last_work_sec": None}


def on() -> bool:
    return _on


# ───────── フォルダとファイルを見る(NAS) ─────────
def _key_of(p: Path):
    d = p.parent
    if d.parent == WORK:
        return ("W", d.name)
    if d.parent == DONE:
        return ("D", d.name)
    return None


def _list_dirs(sc: str) -> dict:
    """{フォルダ名: 更新時刻}。Windows では一覧と一緒に更新時刻も返るので、1フォルダずつ聞かない"""
    out = {}
    with os.scandir(_DIR[sc]) as it:
        for e in it:
            try:
                if e.is_dir():
                    out[e.name] = e.stat().st_mtime_ns
            except OSError:
                out[e.name] = None
    return out


def _read_text(p: Path) -> str:
    from . import store
    STATS["reads"] += 1
    return store._retry(lambda: p.read_text(encoding="utf-8-sig"))


def _scan_folder(k: tuple, mt=None, reread: bool = False) -> None:
    """1フォルダを見て、変わったページだけ読む。見ている間にアプリが保存したら結果を捨てて、もう一度見る印を付ける"""
    base = _DIR[k[0]] / k[1]
    with _lock:
        g0 = _gen.get(k, 0)
        old = dict(_folders.get(k) or {})
        known_mt = _fmt.get(k)
    STATS["folder_scans"] += 1
    new, bad = {}, False
    try:
        with os.scandir(base) as it:
            ents = [(e.name, e.stat()) for e in it if _PAGE.search(e.name)]
    except (FileNotFoundError, NotADirectoryError):
        ents = None
    # フォルダの更新時刻が変わったのに大きさも時刻も同じ = 時刻を元に戻す書き方(再計算)をほかのプログラムがした → 中身も読む
    moved_mt = mt is not None and known_mt is not None and mt != known_mt
    now = time.time()
    for name, st in ents or []:
        sig = (st.st_mtime_ns, st.st_size)
        o = old.get(name)
        if o and o.sig == sig and not moved_mt and not (reread and now - o.read_at > REREAD_SEC):
            new[name] = o
            continue
        p = base / name
        try:
            t = _read_text(p)
            json.loads(t)
        except FileNotFoundError:
            bad = True
            continue
        except (OSError, ValueError):        # 書いている途中・使用中 → 前の中身のまま。次の回にもう一度読む
            bad = True
            if o:
                new[name] = o
            continue
        if o and o.text == t:                # 時刻だけ変わった
            new[name] = Page(p, sig, t, o.row, o.user_cust, now)
        else:
            new[name] = Page(p, sig, t, None, False, now)
    global _dirty
    with _lock:
        if _gen.get(k, 0) != g0:
            _pending.add(k)
            return
        if ents is None or not new:
            _folders.pop(k, None)
        else:
            _folders[k] = new
        if ents is None:
            _fmt.pop(k, None)
        elif bad:
            _fmt[k] = -1                     # 次の回に必ず見直す
        elif mt is not None:
            _fmt[k] = mt
        if any(n not in new for n in old):   # 消えた = 【2】⇔【3】の移動かもしれない → 相手も見てから一覧に出す
            _pending.add(("D" if k[0] == "W" else "W", k[1]))
        if len(new) != len(old) or any(old.get(n) is not x for n, x in new.items()):
            _dirty = True
            _dbdirty.add(k)
        elif mt is not None and mt != known_mt:
            _dbdirty.add(k)


def _scan_many(items: list, reread: bool = False, progress: bool = False) -> None:
    def one(x):
        try:
            _scan_folder(x[0], x[1], reread)
        except OSError as ex:
            with _lock:
                _fmt[x[0]] = -1
            _nas(ex)
        if progress:
            _build["done"] += 1
    if len(items) <= 1 or _pool is None:
        for x in items:
            one(x)
    else:
        list(_pool.map(one, items))


def _nas(ex) -> None:
    """NAS に届かない時は1回だけ知らせる(戻ったらそれも出す)。一覧は控えをそのまま出し続ける"""
    global _nas_error
    if ex and not _nas_error:
        print(f"データの場所(NAS)を読めません。一覧は前に読んだ控えを出しています(設定・通信の確認: NAS の電源・LAN): {type(ex).__name__}: {ex}")
    elif not ex and _nas_error:
        print("データの場所(NAS)が読めるようになりました")
    _nas_error = str(ex) if ex else ""


def refresh_work() -> None:
    """【2】は毎回フォルダの中まで見る(解析AIなど、アプリの外から書かれる)"""
    t0 = time.monotonic()
    with _work_lock:
        if _work_at[0] > t0:                     # 待っている間に、ほかの処理が今の【2】を見終わった
            return
        _work_at[0] = time.monotonic()
        try:
            dirs = _list_dirs("W")
        except FileNotFoundError:
            dirs = {} if BASE.exists() else None
        except OSError as ex:
            _nas(ex)
            dirs = None
        if dirs is None:
            return
        with _lock:
            known = [k for k in _folders if k[0] == "W" and k[1] not in dirs]
        _scan_many([(("W", n), mt) for n, mt in dirs.items()] + [(k, None) for k in known])
    STATS["last_work_sec"] = round(time.monotonic() - t0, 2)


def refresh_done(first: bool = False) -> None:
    """【3】は親フォルダの一覧1回で済ませ、変わったフォルダだけ見る"""
    t0 = time.monotonic()
    with _done_lock:
        try:
            dirs = _list_dirs("D")
        except OSError as ex:
            with _lock:
                have = any(k[0] == "D" for k in _folders)
            if have or not BASE.exists():
                _nas(ex)
            return
        _nas(None)
        with _lock:
            have = {k[1] for k in _folders if k[0] == "D"}
            todo = [(("D", n), mt) for n, mt in dirs.items() if mt is None or _fmt.get(("D", n)) != mt]
            lost = [(("D", n), None) for n in have if n not in dirs]
        todo.sort(key=lambda x: x[1] or 0, reverse=True)       # 新しい物から(初めて作る時も、新しい図面から先に出せる)
        if first:
            _build.update(done=0, total=len(todo))
        _scan_many(todo + lost, progress=first)
    STATS["last_done_sec"] = round(time.monotonic() - t0, 2)


def _roll_check() -> None:
    """【3】を少しずつ照合(手で上書きされた物・時刻に出ない書き換えを拾う)"""
    global _roll
    if not _roll:
        with _lock:
            _roll = [k for k in _folders if k[0] == "D"]
    part, _roll = _roll[:ROLL_FOLDERS], _roll[ROLL_FOLDERS:]
    if part:
        _scan_many([(k, None) for k in part], reread=True)


def _flush() -> None:
    """アプリが動かした・書いたフォルダだけ、今すぐ見直す"""
    if not _pending:
        return
    with _flush_lock:
        for _ in range(4):
            with _lock:
                ks = list(_pending)
                _pending.clear()
            if not ks:
                return
            _scan_many([(k, None) for k in ks])


# ───────── アプリの中の書き込みを控えに反映 ─────────
def saved(p: Path, text: str) -> None:
    """store.save() の直後に呼ぶ"""
    k = _key_of(p) if _on else None
    if not k:
        return
    global _dirty
    try:
        st = p.stat()
        fm = p.parent.stat().st_mtime_ns
    except OSError:
        touch(p)
        return
    with _lock:
        _gen[k] = _gen.get(k, 0) + 1
        d = dict(_folders.get(k) or {})
        o = d.get(p.name)
        if o and o.text == text:
            d[p.name] = Page(p, (st.st_mtime_ns, st.st_size), text, o.row, o.user_cust, time.time())
        else:
            d[p.name] = Page(p, (st.st_mtime_ns, st.st_size), text, None, False, time.time())
            _dirty = True
        _folders[k] = d
        if _fmt.get(k) != -1:
            _fmt[k] = fm
        _dbdirty.add(k)


def resig(p: Path) -> None:
    """更新時刻だけ戻した後(再計算など)に呼ぶ"""
    k = _key_of(p) if _on else None
    if not k:
        return
    try:
        st = p.stat()
    except OSError:
        return
    with _lock:
        o = (_folders.get(k) or {}).get(p.name)
        if o:
            _gen[k] = _gen.get(k, 0) + 1
            o.sig = (st.st_mtime_ns, st.st_size)
            _dbdirty.add(k)


def touch(p: Path) -> None:
    """ページのファイル・フォルダを動かした後に呼ぶ(フォルダでもファイルでもよい)。【2】【3】の同じ名前を両方見直す"""
    if not _on:
        return
    p = Path(p)
    for b in (WORK, DONE):
        try:
            name = p.relative_to(b).parts[0]
        except (ValueError, IndexError):
            continue
        with _lock:
            for sc in ("W", "D"):
                _gen[(sc, name)] = _gen.get((sc, name), 0) + 1
                _pending.add((sc, name))


def seen(p: Path, text: str) -> None:
    """正本を読んだ時、控えと違っていたら(外から上書きされていた)見直す"""
    k = _key_of(p) if _on else None
    if not k:
        return
    with _lock:
        o = (_folders.get(k) or {}).get(p.name)
        if o is None or o.text != text:
            if o:
                o.sig = None
            _pending.add(k)


# ───────── 読む ─────────
def paths(scope: str) -> list:
    """store.iter_json() の中身。【2】は今のフォルダを見てから返す"""
    _ready.wait()
    if scope in ("work", "all"):
        refresh_work()
    _flush()
    want = {"work": "W", "done": "D"}.get(scope, "WD")
    with _lock:
        return sorted(x.path for k, d in _folders.items() if k[0] in want for x in d.values())


def page(p: Path) -> Optional[Page]:
    k = _key_of(p) if _on else None
    if not k:
        return None
    with _lock:
        o = (_folders.get(k) or {}).get(p.name)
        return o if o and o.sig else None


def mtime(p: Path) -> float:
    o = page(p)
    return o.sig[0] / 1e9 if o else p.stat().st_mtime


def _depsig() -> tuple:
    from . import customers, quote_sheet
    return (fresh.mtime_ns(customers.FILE), fresh.mtime_ns(quote_sheet.LAST_CONTACT), fresh.mtime_ns(CONFIG / "processes.yaml"))


def _publish() -> None:
    from . import store
    store._SEEN_HOLD["on"] = True
    try:
        _publish0()
    finally:
        store._SEEN_HOLD["on"] = False


def _publish0() -> None:
    """行を作り(変わったページだけ)、変わった行の番号を進める。_lock の中で呼ぶ"""
    global _dirty, _ver, _deps
    from . import store
    dep = _depsig()
    if dep != _deps:
        if _deps is not None and dep[2] != _deps[2]:       # 処理名の設定が変わった → 全部作り直す
            store._LABELS.clear()
            for d in _folders.values():
                for x in d.values():
                    x.row = None
        for k, d in _folders.items():                      # 客先名・最後の担当は、行のその欄だけ直す(図面は読まない)
            for x in d.values():
                if x.row:
                    c = store._canon_customer(x.row.get("customer_raw"), x.user_cust)
                    a = None if x.row.get("contact") else store._auto_contact(c)
                    if c != x.row.get("customer") or a != x.row.get("contact_auto"):
                        x.row = {**x.row, "customer": c, "contact_auto": a}
                        _dbdirty.add(k)
        _deps, _dirty = dep, True
    if not _dirty:
        return
    now, cur = _ver + 1, set()
    changed = False
    for x in sorted((x for d in _folders.values() for x in d.values()), key=lambda x: str(x.path)):
        s = x.path.stem
        if s in cur:                                       # 移動の途中で両方にある時は【2】を採る(今までと同じ)
            continue
        if x.row is None:
            try:
                rec = json.loads(x.text)
                x.row, x.user_cust = store.summary(rec, x.path), store._user_customer(rec)
            except Exception as ex:  # noqa: BLE001  1つのおかしなデータで一覧全体を止めない
                print(f"一覧に出せないページがあります(入力データの修正): {x.path} … {type(ex).__name__}: {ex}")
                x.row = {}
            _dbdirty.add(_key_of(x.path))
        if not x.row:
            continue
        cur.add(s)
        o = _pub.get(s)
        if o and o[1] is x.row:
            continue
        js = json.dumps(x.row, ensure_ascii=False, default=str)
        if o and o[2] == js:
            o[1] = x.row
            continue
        _pub[s] = [now, x.row, js]
        _gone.pop(s, None)
        _pubdirty.add(s)
        changed = True
    for s in [s for s in _pub if s not in cur]:
        _pub.pop(s)
        _gone[s] = now
        _pubdirty.add(s)
        changed = True
    if changed:
        _ver = now
    _dirty = False


def rows(scope: str = "all") -> list:
    _ready.wait()
    _flush()
    with _lock:
        _publish()
        rs = [v[1] for v in _pub.values()]
    return rs if scope == "all" else [r for r in rs if r.get("scope") == scope]


def cursor() -> str:
    return f"{_epoch}:{_ver}"


def building() -> Optional[dict]:
    return None if _ready.is_set() else dict(_build)


def partial_rows() -> list:
    """初めて控えを作っている間: 読めた分だけ(新しいフォルダから読んでいる)"""
    with _lock:
        global _dirty
        _dirty = True
        _publish()
        return [v[1] for v in _pub.values()]


def delta(since: str) -> Optional[dict]:
    """since(前に渡した番号)より後に変わった行。番号が分からない時は None(全部渡す)"""
    ep, _, v = (since or "").rpartition(":")
    _ready.wait()
    _flush()
    with _lock:
        _publish()
        if ep != _epoch or not v.isdigit() or int(v) > _ver:
            return None
        v = int(v)
        if v == _ver:
            return {"rows": [], "removed": [], "cursor": cursor(), "total": len(_pub)}
        return {"rows": [x[1] for x in _pub.values() if x[0] > v], "removed": [s for s, g in _gone.items() if g > v],
                "cursor": cursor(), "total": len(_pub)}


def full_gz(rule_version) -> bytes:
    """全部の行(圧縮済み)。変わっていなければ前に作った物をそのまま渡す"""
    import gzip
    from . import store
    _ready.wait()
    _flush()
    with _lock:
        _publish()
        key = (_ver, _epoch, rule_version)
        if _full["ver"] == key:
            return _full["data"]
        js = {id(v[1]): v[2] for v in _pub.values()}
        order = store.newest_first([v[1] for v in _pub.values()])
        body = '{"rows":[' + ",".join(js[id(r)] for r in order) + "]," + json.dumps(
            {"cursor": cursor(), "total": len(order), "rule_version": rule_version}, ensure_ascii=False)[1:]
    data = gzip.compress(body.encode("utf-8"), 5)
    _full.update(ver=key, data=data)
    return data


def nas_error() -> str:
    return _nas_error


def stats() -> dict:
    with _lock:
        return {"on": _on, "ready": _ready.is_set(), "pages": sum(len(d) for d in _folders.values()), "folders": len(_folders),
                "nas_error": _nas_error, "build": dict(_build), **STATS}


# ───────── サーバー PC のディスクの控え ─────────
def _db_path() -> Path:
    return local_cache.root() / f"図面の控え_{local_cache.base_id()}.db"


def _code_sig() -> str:
    """一覧の行の作り方(プログラム)が変わったら、行だけ作り直す(NAS の図面は読まない)"""
    out = []
    with os.scandir(Path(__file__).parent) as it:
        for e in it:
            if e.name.endswith(".py"):
                st = e.stat()
                out.append((e.name, st.st_mtime_ns, st.st_size))
    return hashlib.sha1((repr(sorted(out)) + str(fresh.mtime_ns(CONFIG / "processes.yaml"))).encode()).hexdigest()


def _open_db() -> sqlite3.Connection:
    f = _db_path()
    f.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(f), check_same_thread=False, timeout=5)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA synchronous=NORMAL")
    c.executescript("""create table if not exists meta(k text primary key, v text);
        create table if not exists folders(sc text, name text, mt integer, primary key(sc, name));
        create table if not exists pages(sc text, folder text, name text, mt integer, size integer, text text, row text, uc integer, at real, primary key(sc, folder, name));
        create table if not exists pub(id text primary key, ver integer, js text);""")
    return c


def _load_db() -> None:
    global _db, _epoch, _ver
    if not local_cache.on_nas():                           # データがこの PC のディスクにある: 控えを置いても速くならない
        _epoch, _ver = uuid.uuid4().hex[:8], 1
        return
    for t in range(2):
        try:
            _db = _open_db()
            m = dict(_db.execute("select k, v from meta"))
            if m and m.get("schema") != SCHEMA:
                raise sqlite3.DatabaseError("控えの形が古い")
            same = m.get("code") == _code_sig()
            for sc, n, mt in _db.execute("select sc, name, mt from folders"):
                _fmt[(sc, n)] = mt
            for sc, fo, n, mt, size, text, row, uc, at in _db.execute("select sc, folder, name, mt, size, text, row, uc, at from pages"):
                _folders.setdefault((sc, fo), {})[n] = Page(_DIR[sc] / fo / n, (mt, size), text,
                                                           json.loads(row) if same and row else None, bool(uc), at or 0)
            for i, v, js in _db.execute("select id, ver, js from pub"):
                if js is None:
                    _gone[i] = v
                else:
                    _pub[i] = [v, None, js]
            _epoch = m.get("epoch") or uuid.uuid4().hex[:8]
            if len(_gone) > 5000:                          # 消えたページの記録はためこまない(画面は1回だけ全件を受け取り直す)
                _gone.clear()
                _db.execute("delete from pub where js is null")
                _epoch = uuid.uuid4().hex[:8]
            # 前の終わり方で最後の数件を書けていなくても、画面が持つ番号と重ならないように大きく進める
            _ver = int(m.get("ver") or 0) + 100000
            STATS["started_from_disk"] = sum(len(d) for d in _folders.values())
            _write_meta()
            return
        except (sqlite3.Error, OSError, ValueError) as ex:
            for d in (_folders, _fmt, _pub, _gone):
                d.clear()
            try:
                if _db:
                    _db.close()
            except sqlite3.Error:
                pass
            _db = None
            if t == 0:                                     # 壊れた・古い控えは消して作り直す(正本は NAS にある)
                for suf in ("", "-wal", "-shm"):
                    try:
                        Path(str(_db_path()) + suf).unlink()
                    except OSError:
                        pass
            else:
                print(f"図面の控えをこの PC のディスクに作れません(動作はします。起動のたびに NAS から読み直します): {type(ex).__name__}: {ex}")
    _epoch, _ver = uuid.uuid4().hex[:8], 1


def _write_meta() -> None:
    _db.executemany("insert or replace into meta values(?,?)",
                    [("schema", SCHEMA), ("epoch", _epoch), ("ver", str(_ver)), ("code", _code_sig()), ("base", str(BASE))])
    _db.commit()


def write_db() -> None:
    """変わった分だけディスクの控えに書く(裏で数秒ごと)"""
    global _db
    from . import store
    store.flush_seen()
    if _db is None:
        return
    with _dblock:
        with _lock:
            fs, ps = set(_dbdirty), set(_pubdirty)
            _dbdirty.clear()
            _pubdirty.clear()
            if not fs and not ps:
                return
            snap = [(k, _fmt.get(k), [(n, x.sig or (0, 0), x.text, x.row, x.user_cust, x.read_at) for n, x in (_folders.get(k) or {}).items()]) for k in fs]
            pubs = [(i, *(( _pub[i][0], _pub[i][2]) if i in _pub else (_gone.get(i, _ver), None))) for i in ps]
            ver = _ver
        try:
            for k, mt, xs in snap:
                _db.execute("delete from pages where sc=? and folder=?", k)
                _db.executemany("insert into pages values(?,?,?,?,?,?,?,?,?)",
                                [(*k, n, s[0], s[1], t, json.dumps(r, ensure_ascii=False, default=str) if r else None, int(bool(u)), at) for n, s, t, r, u, at in xs])
                if mt is None:
                    _db.execute("delete from folders where sc=? and name=?", k)
                else:
                    _db.execute("insert or replace into folders values(?,?,?)", (*k, mt))
            _db.executemany("insert or replace into pub values(?,?,?)", pubs)
            _db.execute("insert or replace into meta values('ver', ?)", (str(ver),))
            _db.commit()
        except (sqlite3.Error, OSError) as ex:
            print(f"図面の控えをディスクに書けません(動作はします。PC の空き容量を確認): {type(ex).__name__}: {ex}")
            try:
                _db.rollback()
                _db.close()
            except sqlite3.Error:
                pass
            _db = None


# ───────── 起動 ─────────
def start() -> None:
    """見積アプリの起動時に1回だけ呼ぶ。準備は裏で行い、すぐ戻る"""
    global _on, _pool
    if _on:
        return
    fresh.TTL = 3.0
    _pool = ThreadPoolExecutor(THREADS, thread_name_prefix="page_index")
    _on = True
    threading.Thread(target=_main, daemon=True, name="page_index").start()


def _main() -> None:
    t0 = time.monotonic()
    try:
        _load_db()
        n0 = STATS["started_from_disk"]
        if n0:                                             # 控えがある: すぐ使えるようにして、違いは裏で確かめる
            with _lock:
                _publish()
            _ready.set()
            STATS["ready_sec"] = round(time.monotonic() - t0, 2)
            print(f"図面の控え: このPCのディスクから {n0}件({STATS['ready_sec']}秒)。変わった図面だけ NAS で確かめます")
        refresh_work()
        refresh_done(first=not n0)
        _flush()
        with _lock:
            _publish()
        if not n0:
            _ready.set()
            STATS["ready_sec"] = round(time.monotonic() - t0, 2)
            print(f"図面の控え: 初めてなので NAS から {sum(len(d) for d in _folders.values())}件を読みました({STATS['ready_sec']}秒)。次の起動からはすぐ出ます")
        write_db()
    except Exception as ex:  # noqa: BLE001
        print(f"図面の控えの準備で失敗(アプリの修正が必要): {type(ex).__name__}: {ex}")
    finally:
        _ready.set()
    td = time.monotonic()
    while True:
        time.sleep(WORK_EVERY / 2)
        try:
            write_db()
            time.sleep(WORK_EVERY / 2)
            refresh_work()
            _roll_check()
            if time.monotonic() - td >= DONE_EVERY:
                refresh_done()
                td = time.monotonic()
            _flush()
            with _lock:
                _publish()
        except Exception as ex:  # noqa: BLE001
            print(f"図面の控えの見回りで失敗(アプリの修正が必要): {type(ex).__name__}: {ex}")
            time.sleep(30)
