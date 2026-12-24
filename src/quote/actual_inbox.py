"""実績原価の取り込み(2026-12-24 ユーザー指示): 図面に書いてある「8×@2800」などの回答単価を、実績原価に入れる。

db/実績原価_取り込み.jsonl に1行ずつ {"id": "…_p001", "cost": 2800, "text": "8×@2800", "by": "Claude"} と書いて置くと、
見積アプリが2分ごとに読んで、1枚ずつ正しい順番で保存する(外からページの JSON を直接書き換えない)。
- もう実績が入っている図面は変えない(人の値が先)。解析がまだの図面は、終わってから入れる
- 見積もりの値段は変わらない(実績は比べるためだけの値)
済んだ分は db/実績原価_済み.jsonl"""
from __future__ import annotations

import json
from datetime import datetime

from .paths import DATA

INBOX = DATA / "db" / "実績原価_取り込み.jsonl"
DONE = DATA / "db" / "実績原価_済み.jsonl"
_SEEN = {"sig": None}


def _lines(p) -> list:
    try:
        out = []
        for ln in p.read_text(encoding="utf-8-sig").splitlines():
            try:
                r = json.loads(ln)
                if isinstance(r, dict) and r.get("id"):
                    out.append(r)
            except ValueError:
                pass
        return out
    except OSError:
        return []


def _put(rec: dict, r: dict) -> str:
    """1枚に入れる。戻り値 = ok / 入れなかった理由。"""
    try:
        cost = float(r.get("cost") or 0)
    except (TypeError, ValueError):
        cost = 0
    if not 0 < cost < 1e8:
        return "金額が正しくない"
    a = dict(rec.get("actual") or {})
    if a.get("cost_unit") or (a.get("buy") or {}).get("lines") or a.get("purchase_machining") or a.get("kind") == "material":
        return "もう実績原価が入っている"
    now = datetime.now().isoformat(timespec="seconds")
    if not a:
        a = {"version": 2, "sell": {}, "buy": {"lines": []}}
    a["cost_unit"] = int(cost) if cost == int(cost) else cost
    a["cost_from"] = {"text": str(r.get("text") or "")[:200], "by": str(r.get("by") or "Claude")[:40], "at": now}
    a["entered_at"] = now
    rec["actual"] = a
    rec.setdefault("adjust_history", []).append({"at": now, "by": a["cost_from"]["by"], "fields": ["actual_cost"], "old": {}, "new": {},
                                                 "note": f"図面の書き込み『{a['cost_from']['text']}』から 実績原価 = {a['cost_unit']}"})
    return "ok"


def apply(lock, limit: int = 20) -> dict:
    from . import store
    try:
        st = INBOX.stat()
    except OSError:
        return {}
    sig = (st.st_mtime_ns, st.st_size)
    if _SEEN["sig"] == sig:
        return {}
    done = {(r["id"], str(r.get("cost"))) for r in _lines(DONE)}
    todo = [r for r in _lines(INBOX) if (r["id"], str(r.get("cost"))) not in done]
    ok, skip, wait = 0, 0, 0
    for r in todo[:limit]:
        with lock:
            try:
                p = store.find(r["id"])
                rec = store.load(p)
                if (rec.get("extraction") or {}).get("status") == "TODO":
                    wait += 1
                    continue
                why = _put(rec, r)
                if why == "ok":
                    store.save(p, rec)
            except (OSError, KeyError, ValueError, SystemExit) as ex:
                why = f"入れられない: {ex}"
        with DONE.open("a", encoding="utf-8") as f:
            f.write(json.dumps({**r, "result": why, "at": datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False) + "\n")
        ok, skip = ok + (why == "ok"), skip + (why != "ok")
    if not wait and len(todo) <= limit:
        _SEEN["sig"] = sig                       # 全部済んだ → ファイルが変わるまで読まない
    if ok or skip:
        print(f"実績原価を {ok} 枚に入れました" + (f"(入れなかった物 {skip} 枚。理由は db/{DONE.name})" if skip else ""))
    return {"ok": ok, "skip": skip, "wait": wait}
