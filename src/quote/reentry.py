"""同じ図面(元PDFのハッシュが同じ)をもう一度入れた時(2026-12-25 ユーザー指示)

- 前の図面があり、30日以内の結果(または解析待ち)なら、新しく保存しない・解析しない。入れた人と時刻だけを足し(input_pc)、一覧では上に出る
- 前の図面が過去ログ(【7】)や、人が「解析不可」にした物なら、使える状態に戻す。片付けた人の一覧では、片付けたまま見せる(input_pc の shelf)
- 30日を過ぎた物・削除した物・分類(フォルダ)が違う物は、新しい図面として入れる(読んだ内容は流用するので解析AIは使わない。値段は今の設定で計算し直す)
  … 前の図面には見積書や実績が付いていることがあるので、書き換えない
- ページごとに見る。一部のページだけ無い時は、そのページだけ新しく入れる"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from . import archive, input_pc, reuse, store

DAYS = reuse.PRICE_DAYS
_IX: dict = {"key": None, "d": {}}
AGAIN: list = []            # 今回の取り込みで「前に入れた図面」だった物(画面に知らせる)


def _index(key) -> dict:
    """{(ハッシュ, ページ): [ページID]}。1回の取り込みで1度だけ作る"""
    if key is None or _IX["key"] != key:
        d: dict = {}
        for r in [r for _p, r in store.load_many(store.iter_json("all"), cached=True)] + [e["rec"] for e in archive._index().values()]:
            s = r.get("source") or {}
            if s.get("sha256") and r.get("id"):
                d.setdefault((s["sha256"], s.get("page")), []).append(r["id"])
        _IX.update(key=key, d=d)
    return _IX["d"]


def added(digest: str, jsons: list, pages=None) -> None:
    """同じ取り込みの中で2つ目が来た時のために、今入れた物も一覧へ"""
    for i, p in zip(pages or range(1, len(jsons) + 1), jsons):
        _IX["d"].setdefault((digest, i), []).append(Path(p).stem)


def _human_skip(rec: dict) -> bool:
    if str(rec.get("skip_reason") or "").startswith("ユーザーがSKIP"):
        return True
    last = next((e for e in reversed(rec.get("fact_edits") or []) if e.get("field") == "status"), None)
    return bool(last and last.get("new") == "SKIP" and last.get("by") not in ("auto", None))


def _pick(ids: list, case: Optional[str]) -> Optional[tuple]:
    """使ってよい前の図面 (path, rec)。使っている物 → 過去ログ の順、その中は新しい順"""
    lim, best = (datetime.now() - timedelta(days=DAYS)).isoformat(timespec="seconds"), None
    for i in dict.fromkeys(ids):
        p = store.find(i)
        if not p or not p.with_suffix(".pdf").exists():     # 記録だけ残っていて図面が無い → 新しく入れる
            continue
        try:
            rec = store.load(p)
        except Exception:  # noqa: BLE001
            continue
        if case and reuse._cat(rec) != case:               # 別の案件のフォルダで来た → 案件ごとに分ける(前からの決まり)
            continue
        when = reuse._when(rec, p)
        if (rec.get("extraction") or {}).get("status") != "TODO" and when[:19] < lim:
            continue
        k = (archive.ARCHIVE not in p.parents, when)
        if best is None or k > best[0]:
            best = (k, p, rec)
    return best and best[1:]


def _wake(p: Path, rec: dict) -> tuple:
    """過去ログ・人の「解析不可」から戻す。(今の場所, 前の置き場 archive/SKIP/None)"""
    was = None
    if archive.ARCHIVE in p.parents:
        r = archive.run([p.stem], "RESTORE")
        if r["errors"]:
            raise OSError(r["errors"][0])
        was, p = "archive", store.find(p.stem)
        rec = store.load(p)
    if _human_skip(rec) and archive._state(p, rec) == "SKIP":
        was = was or "SKIP"
        ext, q, now = rec.setdefault("extraction", {}), rec.setdefault("quality", {}), datetime.now().isoformat(timespec="seconds")
        rec["quote_target"], rec["skip_reason"] = True, None
        never = ext.get("status") == "SKIP"                 # 一度も解析していない → 解析待ちへ
        if never:
            ext["status"], rec["quote_target"] = "TODO", None
        q["status"] = "NEEDS_REVIEW"
        rec.setdefault("fact_edits", []).append({"at": now, "by": "auto", "field": "status", "label": "状態(もう一度入れた)", "old": "SKIP", "new": "TODO" if never else "NEEDS_REVIEW"})
        if not never:
            from .estimate import Estimator
            rec = Estimator().apply(rec)
        store.save(p, rec)
        if never and store.DONE in p.parents:
            dst = store.WORK / p.parent.name
            archive._move_files(p.parent, p.stem, dst)
            archive._move_leftovers(p.parent, dst)
            store._moved(dst)
            store._moved(p.parent)
            p = dst / p.name
    return p, was


def take(name: str, digest: str, pages: int, case: Optional[str], pc: Optional[str], key=None) -> tuple:
    """(新しく入れるページの番号 [], 解析待ちに戻ったページの JSON [])。全部前の図面で間に合えば1つ目は空"""
    ix, need, woke, hit = _index(key), [], [], []
    for n in range(1, pages + 1):
        got = _pick(ix.get((digest, n)) or [], case)
        if not got:
            need.append(n)
            continue
        p, rec = got
        try:
            p, was = _wake(p, rec)
        except (OSError, ValueError) as ex:
            print(f"前の図面を戻せなかったので、新しく入れます: {name} {n}ページ … {ex}")
            need.append(n)
            continue
        rec = store.load(p)
        if was and (rec.get("extraction") or {}).get("status") == "TODO":
            woke.append(p)
        if was:
            input_pc.shelve(p.stem, was, pc)
        input_pc.unshelve(p.stem, pc)
        hit.append((p, rec, was))
    if not hit:
        return need, []
    stems = list(dict.fromkeys(p.stem.rsplit("_p", 1)[0] for p, _r, _w in hit))
    for s in stems:
        input_pc.again(s, pc, next((r.get("provenance") or {}).get("input_at") for p, r, _w in hit if p.stem.startswith(s + "_p")), key)
    sts = [archive._state(p, r) for p, r, _w in hit]
    AGAIN.append({"name": name, "pages": len(hit), "first": min(str((r.get("provenance") or {}).get("input_at") or "")[:16] for _p, r, _w in hit),
                  "state": "SKIP" if all(s == "SKIP" for s in sts) else "TODO" if all(s == "TODO" for s in sts) else "DONE", "back": next((w for _p, _r, w in hit if w), None)})
    print(f"前に入れた図面なので、保存も解析もしないで前の結果を出します: {name} {len(hit)}ページ(入っている図面 {'・'.join(stems[:3])})"
          + (f"。残り {len(need)} ページは新しく入れます" if need else ""))
    return need, woke


def drop_source(src: Path, digest: str, stem: Optional[str]) -> bool:
    """同じ中身の元PDFが図面のフォルダに残っている時だけ、【1】の2つ目を消す(容量を使わない)。確かめられない時は False(今まで通り控えに残す)"""
    from .ingest import sha256
    from .paths import ARCHIVE, DONE, WORK
    if not stem:
        return False
    for root in (WORK, DONE, ARCHIVE):
        for f in (root / stem / "_original").glob("*") if (root / stem / "_original").is_dir() else []:
            try:
                if f.is_file() and f.stat().st_size == src.stat().st_size and sha256(f) == digest:
                    src.unlink()
                    return True
            except OSError:
                return False
    return False
