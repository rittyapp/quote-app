"""時間を決めて解析(2026-12-24 ユーザー指示): ○年○月○日○時○分 〜 ○年○月○日○時○分 の間、選んだAIで読み取り待ちを読み続ける。

- 間は、優先順位・「ボタンを押した時だけ」・1日の回数の上限より、この予約が先(トークンを使い切るため)
- 選んだAIが上限に当たって休んでいる間は、いつもの優先順位(自動のAI)に任せ、戻る時刻が来たら次の回からまた選んだAI
- 終わりの2分前からは新しく始めない。終わりの40秒前に動いていれば止める(終わった後のトークンを使わないため)
予約は db/ai_window.json。アプリを起動し直しても続く"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timedelta
from typing import Optional

from . import ai_order
from .paths import DATA

FILE = DATA / "db" / "ai_window.json"
LAST_START = 120                 # 終わりの何秒前から、新しく始めないか
STOP_EARLY = 40                  # 動いている分は、終わりの何秒前に止めるか(見回りは20秒ごと。終わりの時刻を1秒もまたがないように)
MAX_DAYS = 14
_LOCK = threading.RLock()
_T = {"try": 0.0}


def _ts(s) -> float:
    return datetime.fromisoformat(str(s)).timestamp()


def get() -> Optional[dict]:
    with _LOCK:
        try:
            d = json.loads(FILE.read_text(encoding="utf-8"))
            _ts(d["from"]), _ts(d["to"])
            return d if d.get("key") in ai_order.KEYS else None
        except (OSError, ValueError, KeyError, TypeError):
            return None


def _put(d: dict) -> None:
    with _LOCK:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        tmp.replace(FILE)


def save(key: str, start: str, end: str, level: str = "low") -> dict:
    if key not in ai_order.KEYS:
        raise ValueError("使うAIを選んでください")
    if ai_order.load()["mode"][key] == "off":
        raise ValueError(f"{ai_order.LABEL[key]} は「使わない」にしてあります。上の「動作」を変えてから保存してください")
    try:
        a, b = datetime.fromisoformat(str(start)), datetime.fromisoformat(str(end))
        if a.tzinfo or b.tzinfo:
            raise ValueError
    except ValueError:
        raise ValueError("始まりと終わりの年月日と時刻を入れてください") from None
    if b <= a:
        raise ValueError("終わりは、始まりより後にしてください")
    if b.timestamp() - time.time() < LAST_START + 60:
        raise ValueError("終わりの時刻がもう過ぎているか、近すぎます")
    if b - a > timedelta(days=MAX_DAYS):
        raise ValueError(f"長さは {MAX_DAYS} 日までにしてください")
    d = {"key": key, "level": "medium" if level == "medium" else "low", "from": a.isoformat(timespec="minutes"), "to": b.isoformat(timespec="minutes"),
         "at": datetime.now().isoformat(timespec="seconds"), "started": False, "done": False}
    _put(d)
    _T["try"] = 0.0
    print(f"解析AI: 時間を決めて解析を予約しました({ai_order.LABEL[key]}・{a:%m/%d %H:%M} 〜 {b:%m/%d %H:%M})")
    return d


def cancel() -> None:
    """予約の取り消し。動いている解析は止めない(その回で終わり、続きはいつもの優先順位)"""
    with _LOCK:
        if get():
            FILE.unlink(missing_ok=True)
            print("解析AI: 時間を決めた解析の予約を取り消しました")


def now(at: Optional[float] = None) -> Optional[dict]:
    """今、新しく始めてよい予約の時間の中なら、その予約"""
    d, t = get(), at or time.time()
    return d if d and not d.get("done") and _ts(d["from"]) <= t < _ts(d["to"]) - LAST_START else None


def view() -> dict:
    """画面用: 予約と状態(wait / on / last / done)・その間に読めた枚数"""
    from . import ai_usage
    d = get()
    if not d:
        return {"state": None}
    a, b, t = _ts(d["from"]), _ts(d["to"]), time.time()
    state = "done" if d.get("done") or t >= b else "wait" if t < a else "on" if t < b - LAST_START else "last"
    out = {**{k: d[k] for k in ("key", "level", "from", "to")}, "label": ai_order.LABEL[d["key"]], "state": state, "pages": 0, "runs": 0, "new": 0}
    if state != "wait":
        for r in ai_usage.rows((t - a) / 86400 + 1):
            if r.get("kind") == "run" and r.get("engine") == d["key"] and a <= _ts(r["started_at"]) < b:
                out["runs"] += 1
                out["pages"] += len(r.get("done") or [])
                out["new"] += int((r.get("tokens") or {}).get("new") or 0)
    return out


def tick(ar, store, held) -> Optional[str]:
    """20秒ごとに呼ぶ(ar = agent_runner)。何かした時は、した事を返す"""
    d, t = get(), time.time()
    if not d or d.get("done") or t < _ts(d["from"]):
        return None
    key, end = d["key"], _ts(d["to"])
    mine = ar._STATE.get("engine") and ar._alt() == key       # ボタンで選んだ分も、終わりの時刻から先へは続けない
    if t >= end - LAST_START and mine:
        ar._STATE["engine"] = ar._STATE["alt"] = None
    if t >= end - STOP_EARLY:
        st = ar.status(lite=True)
        run = st.get("last") or {}
        _put({**d, "done": True})
        if st.get("running") and (run.get("engine") or "opencode") == key and _ts(run.get("started_at")) < end:
            ar.stop("時間指定の終わり")
        print(f"解析AI: 時間を決めた解析が終わりの時刻になりました({ai_order.LABEL[key]})。続きは、いつもの優先順位で読みます")
        return "end"
    if not d.get("started"):
        ai_order.wake(key)                                    # 「何分か休む」の途中でも、始まりの時刻に一度は頼む
        _put({**d, "started": True})
        print(f"解析AI: 時間を決めた解析を始めます({ai_order.LABEL[key]}・{d['to'].replace('T', ' ')} まで)")
    if t >= end - LAST_START or t - _T["try"] < 60:
        return None
    st = ar.status(lite=True)
    if st.get("running") or ar._STATE.get("preparing") or ar.between():
        return None
    last = st.get("last") or {}
    if ar.stopped_by_user(last) and str(last.get("ended_at") or last.get("started_at") or "") >= d["from"]:
        return None                                           # 予約の時間の中で、人が止めた
    if ar.next_ai() != key:                                   # 休み中など。ほかのAIは、いつもの見回りが始める
        return None
    if not [p for p in store.todo_pages() if p not in held()]:
        return None
    _T["try"] = t
    r = ar.start("時間を決めた解析", None)
    if not r.get("started"):
        print(f"解析AI: {r.get('message')}")
    return "start"


def loop() -> None:
    from . import agent_runner, ai_usage, store
    said = None
    while True:
        time.sleep(20)
        try:
            tick(agent_runner, store, ai_usage.held)
            said = None
        except Exception as ex:  # noqa: BLE001
            if str(ex) != said:
                said = str(ex)
                print(f"[!] 時間を決めた解析ができませんでした(アプリの修正が必要): {type(ex).__name__}: {ex}")


# ------------------------------------------------ 上限の文言から、戻る時刻を読む
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_MON = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_RESET = re.compile(r"resets?\s+(?:at\s+|on\s+)?(?:(mon|tue|wed|thu|fri|sat|sun)[a-z]*,?\s+(?:at\s+)?|(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2}),?\s+(?:at\s+)?)?"
                    r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", re.I)


def reset_at(text: str, base: Optional[datetime] = None) -> Optional[float]:
    """「You've hit your session limit · resets 7:30pm」「resets Mon 12:00am」「resets Dec 25 at 5am」→ 戻る時刻(秒)。分からなければ None"""
    base = base or datetime.now()
    m = re.search(r"limit reached\|(\d{10})\b", text or "")
    if m:
        t = float(m.group(1))
        return t + 60 if base.timestamp() < t < base.timestamp() + 8 * 86400 else None
    m = _RESET.search(text or "")
    if not m or not (m.group(5) or m.group(6)):
        return None
    wd, mo, dd, h, mi, ap = m.groups()
    h, mi = int(h), int(mi or 0)
    if ap:
        if not 1 <= h <= 12:
            return None
        h = h % 12 + (12 if ap.lower() == "pm" else 0)
    try:
        t = base.replace(hour=h, minute=mi, second=0, microsecond=0)
        if mo:
            t = t.replace(month=_MON.index(mo.lower()) + 1, day=int(dd))
            if t < base - timedelta(days=2):
                t = t.replace(year=t.year + 1)
        elif wd:
            t += timedelta(days=(_DAYS.index(wd.lower()) - t.weekday()) % 7)
            if t < base - timedelta(minutes=10):
                t += timedelta(days=7)
        elif t < base - timedelta(minutes=10):                # 数分前の時刻 = 今ちょうど戻った所
            t += timedelta(days=1)
    except ValueError:
        return None
    if t > base + timedelta(days=8):
        return None
    return max(t, base).timestamp() + 60                      # 時計のずれの分、1分待つ
