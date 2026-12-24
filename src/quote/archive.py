r"""【7】archive(2026-10-30 ユーザー指示)。使わなくなった解析済みの図面を、一覧・計算の対象から外して置いておく場所。

規則(ユーザー合意):
  - TODO は archive にできない。TODO から変えられるのは SKIP だけ。解析済みの SKIP は archive にできる(一度も解析していない SKIP は削除か TODO)。
  - SKIP は「削除」(=【7】archive\_削除済み へ移す。最後に消すのは人)と「TODOに戻す」ができる。
  - archive からできるのは「戻す」(=【3】へ)だけ。
  - 状態が混ざった選択は一括変更できない(選んだ全部がその操作の対象である時だけ)。
移動は「移動一覧」(db/archive_journal.json)に先に書いてから行う。途中で止まっても resume() で続きから再開できる。
archive の図面は【7】archive\<フォルダ>\ に置き(ページ単位)、小さな索引(db/archive_index.json)に
「一覧の1行」と「類似検索・曲線・実績比較に必要な項目だけ」を持つ。これで一覧や計算は archive の中のファイルを開かない。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional

from .paths import ARCHIVE, BASE, CONFIG, DB, DONE, TRASH, WORK

JOURNAL = DB / "archive_journal.json"
INDEX = DB / "archive_index.json"
TRASHED = DB / "archive_trashed.json"
ACTIONS = {"ARCHIVE": "archive", "RESTORE": "restore", "DELETE": "trash"}
_LOCK = threading.RLock()
_CACHE: dict = {"mt": None, "data": None}
_HEAVY = ("fact_edits", "adjust_history", "reanalyze_history", "ai_conflicts", "techs_input")


def _rel(p: Path) -> str:
    return p.relative_to(BASE).as_posix()


def _abs(s: str) -> Path:
    return BASE / s


def _atomic(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def include_in_analysis() -> bool:
    try:
        import yaml
        return bool((yaml.safe_load((CONFIG / "archive.yaml").read_text(encoding="utf-8")) or {}).get("include_in_analysis", True))
    except (OSError, ValueError):
        return True


# ---- 索引
def _index() -> dict:
    from . import fresh
    mt = fresh.mtime_ns(INDEX)
    if _CACHE["data"] is not None and _CACHE["mt"] == mt:
        return _CACHE["data"]
    data = {}
    if mt is not None:
        try:
            data = json.loads(INDEX.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
    _CACHE.update(mt=mt, data=data)
    return data


def _save_index(data: dict) -> None:
    from . import fresh
    _atomic(INDEX, data)
    fresh.forget(INDEX)
    mt = fresh.mtime_ns(INDEX)
    _CACHE.update(mt=mt, data=data if mt is not None else None)


def _slim(rec: dict) -> dict:
    s = {k: v for k, v in rec.items() if k not in _HEAVY}
    ext = dict(s.get("extraction") or {})
    for k in ("evidence", "notes"):
        ext.pop(k, None)
    s["extraction"] = ext
    return s


def _entry(path: Path) -> dict:
    from . import store
    rec = store.load(path)
    row = store.summary(rec, path)
    row["scope"] = "archive"
    return {"row": row, "rec": _slim(rec)}


def rows() -> list:
    from . import store
    from .ai_names import code                 # 索引には元の名前が残っているので、出す時に略称へ(2026-12-22)
    return store.newest_first([{**e["row"], "ai_by": code(e["row"].get("ai_by")) or None} for e in _index().values()])


def count() -> int:
    return len(_index())


def recs() -> list:
    """類似検索・曲線・実績比較に足す archive の図面(索引の簡易版)。設定で外せる"""
    return [e["rec"] for e in _index().values()] if include_in_analysis() else []


def path_of(rec_id: str) -> Optional[Path]:
    e = _index().get(rec_id)
    if not e:
        return None
    p = ARCHIVE / e["row"]["folder"] / f"{rec_id}.json"
    return p if p.exists() else None


def reconcile_index() -> dict:
    """【7】archive の中身と索引を合わせる(移動の途中で止まった後・手で入れ替えた時)。"""
    with _LOCK:
        data = dict(_index())
        on_disk = {p.stem: p for p in ARCHIVE.glob("*/*_p*.json")} if ARCHIVE.exists() else {}
        added = removed = 0
        for k in [k for k in data if k not in on_disk]:
            data.pop(k)
            removed += 1
        for k, p in on_disk.items():
            if k not in data:
                try:
                    data[k] = _entry(p)
                    added += 1
                except Exception as ex:  # noqa: BLE001
                    print(f"archive の索引に入れられません: {p.name} … {ex}")
        if added or removed or not INDEX.exists():
            _save_index(data)
        return {"added": added, "removed": removed}


# ---- 移動一覧(再開できる)
def _jload() -> dict:
    try:
        return json.loads(JOURNAL.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"ops": []}


def pending() -> int:
    return sum(1 for o in _jload().get("ops", []) if not o.get("done"))


def _move_files(src_dir: Path, stem: str, dst_dir: Path) -> None:
    dst_dir.mkdir(parents=True, exist_ok=True)
    for f in list(src_dir.glob(stem + ".*")):
        t = dst_dir / f.name
        if t.exists():
            try:
                t.unlink()                    # 途中で止まって両方にある時は、移動元(新しい方)を採る
            except OSError:
                pass
        shutil.move(str(f), t)


def _move_leftovers(src_dir: Path, dst_dir: Path) -> None:
    """フォルダにページが残らなくなったら、残り(_original など)も一緒に移す。"""
    if not src_dir.exists() or any(src_dir.glob("*_p*.json")):
        return
    for f in [f for f in src_dir.rglob("*") if f.is_file()]:
        t = dst_dir / f.relative_to(src_dir)
        t.parent.mkdir(parents=True, exist_ok=True)
        if t.exists():
            try:
                if t.stat().st_size == f.stat().st_size:
                    f.unlink()
                    continue
                t.unlink()
            except OSError:
                pass
        shutil.move(str(f), t)
    shutil.rmtree(src_dir, ignore_errors=True)


def _sha_of_folder(folder: Path) -> list:
    out = []
    for f in (folder / "_original").glob("*.pdf") if (folder / "_original").exists() else []:
        h = hashlib.sha256()
        with open(f, "rb") as fh:
            for ch in iter(lambda: fh.read(1 << 20), b""):
                h.update(ch)
        out.append(h.hexdigest())
    return out


def _run_item(kind: str, it: dict) -> None:
    src, dst, stem = _abs(it["src"]), _abs(it["dst"]), it["stem"]
    if kind == "trash" and not it.get("hashed") and src.exists() and not any(p for p in src.glob("*_p*.json") if p.stem != stem):
        try:
            t = json.loads(TRASHED.read_text(encoding="utf-8")) if TRASHED.exists() else {}
        except (OSError, ValueError):
            t = {}
        for h in _sha_of_folder(src):
            t[h] = {"folder": src.name, "at": datetime.now().isoformat(timespec="seconds")}
        _atomic(TRASHED, t)
        it["hashed"] = True
    if src.exists():
        _move_files(src, stem, dst)
        _move_leftovers(src, dst)
    from . import page_index
    page_index.touch(src)
    page_index.touch(dst)
    it["moved"] = True


def resume() -> dict:
    """移動一覧の続きをやる。アプリの起動時・見回りで呼ぶ(何度呼んでも同じ結果)。"""
    with _LOCK:
        j = _jload()
        todo = [o for o in j.get("ops", []) if not o.get("done")]
        n = 0
        for op in todo:
            for k, it in enumerate(op["items"]):
                if it.get("moved"):
                    continue
                try:
                    _run_item(op["kind"], it)
                except OSError as ex:
                    print(f"archive の移動ができませんでした(使用中?): {it['stem']} … {ex}")
                    continue
                n += 1
                if n % 20 == 0:
                    _atomic(JOURNAL, j)
            if all(i.get("moved") for i in op["items"]):
                op["done"] = True
                op["finished_at"] = datetime.now().isoformat(timespec="seconds")
            _atomic(JOURNAL, j)
        if todo:
            reconcile_index()
            j["ops"] = [o for o in j["ops"] if not o.get("done")][-50:] + [o for o in j["ops"] if o.get("done")][-20:]
            _atomic(JOURNAL, j)
        return {"moved": n}


# ---- 操作
def _state(path: Path, rec: dict) -> str:
    """TODO / SKIP / ARCHIVE / ANALYZED"""
    if ARCHIVE in path.parents:
        return "ARCHIVE"
    st = (rec.get("extraction") or {}).get("status")
    if st == "TODO":
        return "TODO"
    q = rec.get("quality") or {}
    if st == "SKIP" or q.get("status") == "SKIP" or rec.get("quote_target") is False:
        return "SKIP"
    return "ANALYZED"


def eligible(path: Path, rec: dict, action: str) -> Optional[str]:
    """できない時は理由を返す(できる時は None)"""
    s = _state(path, rec)
    if action == "archive":
        if s == "TODO":
            return "TODO は archive にできません(SKIPにするか、解析を待ってください)"
        if s == "SKIP" and (rec.get("extraction") or {}).get("status") in (None, "SKIP"):
            return "一度も解析していない SKIP は archive にできません(削除するか、TODOに戻してください)"
        if s == "ARCHIVE":
            return "すでに archive です"
        if DONE not in path.parents:
            return "まだ【3】に移っていません(解析が終わって移るのを待ってください)"
    elif action == "restore":
        if s != "ARCHIVE":
            return "archive ではありません"
    elif action == "trash":
        if s != "SKIP":
            return "SKIP の図面だけ削除できます"
    return None


def run(ids, status: str) -> dict:
    """一括修正の「archive / 戻す / 削除」。選んだ全部が対象になる時だけ動く(混ざっていたら何もしない)。"""
    from . import store
    action = ACTIONS[status]
    with _LOCK:
        items, errs, found = [], [], []
        for i in ids:
            p = store.find(i)
            if not p:
                errs.append(f"{i}: 見つかりません")
                continue
            rec = store.load(p)
            why = eligible(p, rec, action)
            if why:
                errs.append(f"{i}: {why}")
                continue
            found.append(i)
            folder = p.parent.name
            if action == "archive":
                dst = ARCHIVE / folder
            elif action == "restore":
                dst = DONE / folder
            else:
                dst = TRASH / folder
            items.append({"stem": p.stem, "src": _rel(p.parent), "dst": _rel(dst)})
        if errs:                              # 混ざっている時は、1件も動かさない
            return {"done": [], "reanalyze": [], "errors": errs[:20] + ([f"…ほか {len(errs) - 20} 件"] if len(errs) > 20 else [])}
        j = _jload()
        j.setdefault("ops", []).append({"kind": action, "at": datetime.now().isoformat(timespec="seconds"), "items": items})
        _atomic(JOURNAL, j)
        resume()
        return {"done": found, "reanalyze": [], "errors": []}


def _one_move(kind: str, stem: str, src: Path, dst: Path) -> None:
    """1ページだけ動かす(途中で止まっても、次の起動で続きをやる)"""
    j = _jload()
    j.setdefault("ops", []).append({"kind": kind, "at": datetime.now().isoformat(timespec="seconds"),
                                    "items": [{"stem": stem, "src": _rel(src), "dst": _rel(dst), "hashed": True}]})      # hashed: 「前に削除した図面」の印は付けない(元の図面が残っているため)
    _atomic(JOURNAL, j)
    resume()


def trash_dup(rec_id: str) -> dict:
    """「重複」の図面を消す(【7】archive\\_削除済み へ移す。元の図面はそのまま。2026-12-24 ユーザー指示)"""
    from . import store
    with _LOCK:
        p = store.find(rec_id)
        if not p:
            raise ValueError("もう消えています")
        rec = store.load(p)
        r = rec.get("reuse") or {}
        if not r.get("dup") or ARCHIVE in p.parents:
            raise ValueError("「重複」の図面だけ消せます")
        o = store.find(r.get("from") or "")
        if not o or o.stem == p.stem or ARCHIVE in o.parents:
            raise ValueError("元の図面が見つからないので、消しません(これが最後の1枚です)")
        if rec.get("quotes"):
            raise ValueError("この図面で見積書を出しているので、消しません")
        if rec.get("techs_input"):
            raise ValueError("テックスに入力済みの図面なので、消しません")
        src = p.parent
        _one_move("trash", p.stem, src, TRASH / src.name)
        if p.exists():
            raise ValueError("ファイルが使用中で動かせませんでした。少し待つと自動で続きをします")
        print(f"重複の図面を消しました: {p.stem}(元の図面 {o.stem} は残しています)")
        return {"id": rec_id, "from": str(src.parent.name), "folder": src.name, "keep": o.stem}


def untrash_dup(rec_id: str, base: str, folder: str) -> None:
    """消した直後の「元に戻す」"""
    from .paths import DONE, WORK
    dst = next((b for b in (WORK, DONE) if b.name == base), DONE) / Path(folder).name
    src = TRASH / Path(folder).name
    if not (src / f"{Path(rec_id).name}.json").exists():
        raise ValueError("戻す図面が見つかりません")
    with _LOCK:
        _one_move("restore", Path(rec_id).name, src, dst)
    print(f"消した重複の図面を戻しました: {rec_id}")


def was_trashed(digest: str) -> Optional[dict]:
    try:
        return (json.loads(TRASHED.read_text(encoding="utf-8")) if TRASHED.exists() else {}).get(digest)
    except (OSError, ValueError):
        return None


# ---- archive の再計算(計算結果が古い物だけ。2026-10-30)
def recalc(est=None, force: bool = False, limit: int = 300) -> int:
    """archive の図面のうち、計算が古い物(価格の設定が変わった・ルールの版が違う・計算結果が無い)を計算し直し、索引も更新する。
    図面のファイルは開かず、索引の computed_at で古いか判断する。force=True は全部。書き込みは変更不可の保護を通さず、更新日時は元のまま。"""
    from . import store
    from .estimate import CALC_REV, Estimator
    est = est or Estimator()
    cfg_t = store._price_config_mtime()
    rv = (getattr(est, "rules", None) or {}).get("rule_version")
    with _LOCK:
        data = dict(_index())
        n = 0
        for rid, ent in list(data.items()):
            e = (ent["rec"].get("estimate") or {})
            ca = str(e.get("computed_at") or "")
            stale = force or not e or not ca or (cfg_t and ca < cfg_t) or (rv and e.get("rule_version") not in (None, rv)) \
                or (e.get("status") != "SKIP" and e.get("calc_rev") != CALC_REV)
            if ((ent["rec"].get("adjust") or {}).get("unit_lock") or {}).get("basis") and e:
                continue                                  # ロック中の図面は計算し直さない(2026-12-22)
            if not stale or (ent["rec"].get("extraction") or {}).get("status") in (None, "TODO"):
                continue
            p = ARCHIVE / ent["row"]["folder"] / f"{rid}.json"
            try:
                st = p.stat()
                rec = store.load(p)
                store.run_check(rec, est)
                rec = est.apply(rec)
                tmp = p.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                os.replace(tmp, p)
                os.utime(p, (st.st_atime, st.st_mtime))
                data[rid] = _entry(p)
                n += 1
            except Exception as ex:  # noqa: BLE001
                print(f"archive の再計算ができませんでした: {rid} … {type(ex).__name__}: {ex}")
            if n >= limit:
                break
        if n:
            _save_index(data)
        return n
