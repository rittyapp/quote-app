"""解析AIが使ったトークンと時間の記録、使い過ぎの見張り(2026-12-24 ユーザー指示「バグでトークン消費するとアプリ開発の根幹にかかわる」)

- 1回の作業ごとに logs/ai_usage.jsonl へ1行: 時間・枚数・トークン・コマンドの数・無駄の兆し・アプリの版・手順書の版
- トークンは、それぞれのAIが自分のPCに残している記録を「見るだけ」で数える(AIには聞かないので、数えるのにトークンは使わない)
    OpenCode = ~/.local/share/opencode/opencode.db / Claude = ~/.claude/projects の .jsonl / ChatGPT・Gemini = 作業のログ
  図面の中身や会話の文は記録に写さない。数だけ
- 見張り: 始める前に run.py がAIと同じ環境で動くか確かめる(動かなければ始めない)。作業中に無駄の兆しがはっきり出たら止める。
  同じ図面で何度も結果が出なければ、自動では頼まない(人がボタンを押せば読む)"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import statistics
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from .paths import DATA, LOGS

FILE = LOGS / "ai_usage.jsonl"
KEYS = ("input", "output", "reasoning", "cache_read", "cache_write")
HOLD_TIMES, HOLD_HOURS = 3, 24               # 同じ図面で結果の出ない作業が 24時間に3回 → 自動では頼まない
SLOW_MIN, MANY_CALLS = 6.0, 40               # 1枚あたり: これを超えたら「多い」の知らせ
RATIO, BASE_N = 3.0, 5                       # ふだん(同じAIの直近の作業の真ん中)の3倍を超えたら知らせ。5回分たまってから
STOP_RATIO = 6.0                             # ふだんの6倍で止める
_LOCK = threading.Lock()


# ------------------------------------------------ トークン
def _zero() -> dict:
    return {**dict.fromkeys(KEYS, 0), "calls": 0}


def _same_dir(a: str, b: str) -> bool:
    """同じ作業フォルダか。AIの側は M: のドライブを \\\\サーバー\\… の形で残すことがあるので、最後のフォルダ名で比べる"""
    n = lambda x: str(x or "").replace("\\", "/").rstrip("/").lower().split("/")[-1]   # noqa: E731
    return n(a) == n(b)


def _opencode(cwd: str, t0: float, t1: float) -> Optional[dict]:
    db = Path.home() / ".local" / "share" / "opencode" / "opencode.db"
    if not db.exists():
        return None
    out, hit = _zero(), False
    c = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=3)
    try:
        ses = [i for i, d in c.execute("select id, directory from session where time_created between ? and ?", (int(t0 * 1000), int(t1 * 1000))) if _same_dir(d, cwd)]
        for s in ses:
            for (d,) in c.execute("select data from message where session_id = ?", (s,)):
                m = json.loads(d)
                if m.get("role") != "assistant":
                    continue
                t, hit = m.get("tokens") or {}, True
                ca = t.get("cache") or {}
                for k, v in (("input", t.get("input")), ("output", t.get("output")), ("reasoning", t.get("reasoning")), ("cache_read", ca.get("read")), ("cache_write", ca.get("write"))):
                    out[k] += int(v or 0)
                out["calls"] += 1
    finally:
        c.close()
    return out if hit else None


def _claude(cwd: str, t0: float, t1: float) -> Optional[dict]:
    seen: dict = {}
    for f in (Path.home() / ".claude" / "projects").glob("*/*.jsonl"):
        try:
            if f.stat().st_mtime < t0:
                continue
            for ln in f.read_text(encoding="utf-8", errors="replace").splitlines():
                if '"usage"' not in ln:
                    continue
                d = json.loads(ln)
                m = d.get("message") or {}
                at = datetime.fromisoformat(str(d.get("timestamp")).replace("Z", "+00:00")).timestamp()
                if d.get("type") == "assistant" and t0 <= at <= t1 and _same_dir(d.get("cwd"), cwd):
                    seen[m.get("id")] = m.get("usage") or {}          # 1回の返事が何行にも分かれる → id で1つに
        except (OSError, ValueError):
            continue
    if not seen:
        return None
    out = _zero()
    for u in seen.values():
        for k, n in (("input", "input_tokens"), ("output", "output_tokens"), ("cache_read", "cache_read_input_tokens"), ("cache_write", "cache_creation_input_tokens")):
            out[k] += int(u.get(n) or 0)
        out["calls"] += 1
    return out


def tokens(engine: str, cwd: str, t0: float, t1: Optional[float] = None, log: str = "") -> Optional[dict]:
    """その時間に使ったトークン。記録が見つからなければ None(0 とは書かない)"""
    try:
        t0, t1 = t0 - 2, (t1 or time.time()) + 5
        if engine == "opencode":
            u = _opencode(cwd, t0, t1)
        elif engine == "claude":
            u = _claude(cwd, t0, t1)
        elif engine == "gemini":
            from .agent_runner import _gem_usage
            g = _gem_usage(log)
            u = {**_zero(), "input": int(g.get("input_tokens") or 0), "output": int(g.get("output_tokens") or 0), "reasoning": int(g.get("thinking_tokens") or 0), "cache_read": int(g.get("cache_read_tokens") or 0)} if g else None
        else:
            m = re.search(r"tokens used:?\s*([\d,]+)", _text(log), re.I)
            u = {**_zero(), "input": int(m[1].replace(",", ""))} if m else None
    except Exception:  # noqa: BLE001  記録の形が変わった等。解析は止めない
        return None
    if u:
        u["total"] = sum(u[k] for k in KEYS)
        u["new"] = u["total"] - u["cache_read"]             # 使い回し(キャッシュ)を除いた分
    return u


# ------------------------------------------------ ログから数える物・無駄の兆し
SIGNS = (("python_hunt", "Python を探し回っている", r"(?im)^\s*\$.*(?:Get-Command\s+(?:python|py)\b|where(?:\.exe)?\s+(?:python|py)\b|\bpy(?:thon)?3?(?:\.exe)?\s+(?:--version|-V)\b|WindowsApps\\python)", 3),
         ("pixel", "画像の画素を1つずつ読んでいる", r"\.GetPixel\(", 1),
         ("big_list", "長いファイル一覧を出している", r"(?im)^\s*(?:[A-Z]:\\|\\\\|/)\S*[\\/].*\.(?:pyc|pyd|dll|lib|py|json|yaml|md)\s*$", 80),
         ("app_source", "アプリのプログラムを読んでいる", r"(?m)^\s*(?:→ Read|✱ Grep).*【6】DATA/(?:src/|run\.py|app\.py)", 3))
STOP_SIGNS = {"python_hunt": 5, "pixel": 1, "big_list": 300}


def _text(rel: str) -> str:
    try:
        from .agent_runner import _ANSI, _dec
        with open(DATA / str(rel or "?"), "rb") as fh:
            return _ANSI.sub("", _dec(fh.read(3_000_000)))
    except OSError:
        return ""


def scan(text: str) -> dict:
    """作業のログ → コマンド・読む・書く・できなかった の数と、無駄の兆し"""
    n = {k: len(re.findall(rf"(?m)^\s*{re.escape(c)}\s", text)) for k, c in (("cmd", "$"), ("read", "→"), ("write", "←"), ("search", "✱"), ("miss", "✗"))}
    n["images"] = len(re.findall(r"(?m)^\s*→ Read .*\.png", text))
    n["kb"] = round(len(text.encode("utf-8", "replace")) / 1024)
    sg = {k: c for k, _, p, m in SIGNS if (c := len(re.findall(p, text))) >= m}
    return {"n": n, "signs": sg}


def rows(days: float = 30) -> list:
    since = (datetime.now() - timedelta(days=days)).isoformat()
    out = []
    try:
        for ln in FILE.read_text(encoding="utf-8").splitlines()[-5000:]:
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if str(r.get("started_at") or "") >= since:
                out.append(r)
    except OSError:
        pass
    return out


def usual(engine: str, model: str = "") -> Optional[int]:
    """ふだんの1枚あたりのトークン(使い回しを除く)。無駄の兆しの無い、結果の出た直近20回の真ん中"""
    v = [r["per_page"]["new"] for r in rows(60) if r.get("kind") == "run" and r.get("engine") == engine and (r.get("per_page") or {}).get("new") and not r.get("signs")][-20:]
    return int(statistics.median(v)) if len(v) >= BASE_N else None


def _warns(r: dict) -> list:
    w, lab = [], {k: t for k, t, _, _ in SIGNS}
    w += [f"{lab[k]}({c}回)" for k, c in (r.get("signs") or {}).items()]
    pp, n = r.get("per_page") or {}, len(r.get("pages") or [])
    if r.get("quota"):
        return w                                       # 枠切れですぐ終わった物は、無駄づかいではない
    if n and not r.get("done") and ((r.get("tokens") or {}).get("new") or (r.get("minutes") or 0) >= 1):
        w.append("1枚も終わっていない")
    if (pp.get("minutes") or 0) > SLOW_MIN:
        w.append(f"1枚に {pp['minutes']:g}分(ふだんは2分くらい)")
    if (pp.get("calls") or 0) > MANY_CALLS:
        w.append(f"1枚に {pp['calls']:g}回の操作")
    u = usual(r.get("engine") or "", r.get("model") or "")
    if u and (pp.get("new") or 0) > u * RATIO:
        w.append(f"1枚のトークンがふだんの {pp['new'] / u:.1f}倍")
    return w


def make(run: dict, done: Optional[list], cwd: str, kind: str = "run") -> dict:
    t0 = datetime.fromisoformat(run["started_at"]).timestamp()
    t1 = datetime.fromisoformat(run["ended_at"]).timestamp() if run.get("ended_at") else time.time()
    eng = run.get("engine") or "opencode"
    sc = scan(_text(run.get("log") or ""))
    tk = tokens(eng, cwd, t0, t1, run.get("log") or "")
    pages = list(run.get("pages") or [])
    n = max(1, len(done or []) or len(pages) or 1)
    ops = sum(sc["n"][k] for k in ("cmd", "read", "write", "search", "miss")) or ((tk or {}).get("calls") or 0)
    r = {"kind": kind, "started_at": run["started_at"], "ended_at": run.get("ended_at"), "minutes": round((t1 - t0) / 60, 1), "engine": eng, "model": run.get("model"), "reason": run.get("reason"),
         "pages": pages, "done": list(done or []), "result": run.get("stopped") or run.get("returncode"), "quota": bool(run.get("quota_text")), "tokens": tk, "ops": ops, "count": sc["n"], "signs": sc["signs"],
         "per_page": {"minutes": round((t1 - t0) / 60 / n, 1), "calls": round(ops / n, 1), "new": round(tk["new"] / n) if tk else None, "total": round(tk["total"] / n) if tk else None},
         "page_times": {p: m for p, m in (run.get("page_times") or {}).items() if p in (done or [])}, "lag_min": run.get("lag_min"), "levels": _levels(done or []),
         "log": run.get("log"), **_versions()}
    r["warn"] = _warns(r) if kind == "run" else []
    return r


def _levels(ids: list) -> dict:
    from . import store
    from .ai_tools import _path
    out = {}
    for p in ids:
        try:
            out[p] = level(store.load(_path(p)))
        except (SystemExit, Exception):  # noqa: BLE001  難しさが分からなくても、使った量の記録は残す
            pass
    return out


def _versions() -> dict:
    try:
        from .ai_tools import guide_rev
        from .updater import brief
        return {"app": (brief() or {}).get("head"), "guide": guide_rev()}
    except Exception:  # noqa: BLE001
        return {}


def add(r: dict) -> None:
    with _LOCK:
        try:
            LOGS.mkdir(parents=True, exist_ok=True)
            with FILE.open("a", encoding="utf-8") as f:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        except OSError as ex:
            print(f"トークンの記録を書けませんでした(解析は続けます): {ex}")


def man(n) -> str:
    return "記録なし" if n is None else f"{n / 10000:.1f}万" if n >= 10000 else f"{n:,}"


def record(run: dict, done: Optional[list], cwd: str) -> dict:
    """作業が終わった → 記録して、常駐モニターのログに1行出す"""
    try:
        r = make(run, done, cwd)
        add(r)
        t = r["tokens"]
        print(f"解析AI 使った量: {r['minutes']:g}分・{len(r['done'])}/{len(r['pages'])}枚・操作 {r['ops']}回・トークン {man(t['new']) if t else '記録なし'}"
              + (f"(ほかに使い回し {man(t['cache_read'])})" if t and t["cache_read"] else "") + (f" ・ 1枚あたり {r['per_page']['minutes']:g}分 / {man(r['per_page']['new'])}" if r["done"] else ""))
        if r["warn"]:
            print(f"[!] 解析AIの無駄づかいの疑い: {' ・ '.join(r['warn'])}(常駐モニター「作業の履歴」で見られます)")
        return r
    except Exception as ex:  # noqa: BLE001
        print(f"[!] 解析AIの使った量を記録できませんでした(アプリの修正が必要。解析は続けます): {type(ex).__name__}: {ex}")
        return {}


def note(kind: str, engine: str, cwd: str, t0: float, model: str = "", reason: str = "") -> None:
    """図面の解析ではない使い方(トークン確認・書式の解析など)も残す"""
    try:
        now = datetime.now().isoformat(timespec="seconds")
        add(make({"started_at": datetime.fromtimestamp(t0).isoformat(timespec="seconds"), "ended_at": now, "engine": engine, "model": model, "reason": reason}, None, cwd, kind))
    except Exception:  # noqa: BLE001
        pass


# ------------------------------------------------ 1枚の時間(モデルごと・図面の難しさごと)
# はじめの値は、2026-11-25〜12-19 の実績 83回・223枚から: 1枚の真ん中 1.1分、95% が 4.4分以内、正常に終わった1枚だけの作業の最長 5.2分
WARN_MIN, STOP_MIN, ENOUGH = 5.0, 10.0, 20
LEVELS = ("簡単", "ふつう", "難しい")


def level(rec: dict) -> str:
    """図面の難しさ: 穴・公差・加工の種類の数と、分かれた材料の数から(解析済み729枚を3つに分けた境目)"""
    f = rec.get("features") or {}
    cnt = lambda v: len(v) if isinstance(v, (list, tuple)) else int(v) if isinstance(v, (int, float)) else 1 if v else 0   # noqa: E731  AIが一覧ではなく数(3 など)で書くことがある(2026-12-24)
    n = cnt(f.get("holes")) + cnt(f.get("geometric_tolerances")) + (1 if f.get("tight_tolerance_dims") else 0)
    n += sum(1 for k, v in f.items() if k.endswith("_count") and isinstance(v, (int, float)) and v) + 3 * cnt(rec.get("materials"))
    return LEVELS[0 if n < 3 else 1 if n < 6 else 2]


def _mkey(engine: str, model: str) -> str:
    return f"{engine or 'opencode'}|{re.sub(r'[(].*', '', str(model or '')).strip()}"


def _pages(rs: Optional[list] = None) -> dict:
    """{モデル: [{min, level, lag}]}。終わった図面だけ。無駄の兆しがあった作業は、ふだんの時間を決めるのに使わない"""
    out: dict = {}
    for r in rows(90) if rs is None else rs:
        if r.get("kind") != "run" or r.get("signs") or not r.get("done"):
            continue
        t, lv = r.get("page_times") or {}, r.get("levels") or {}
        for p in r["done"]:
            m = t.get(p, (r.get("per_page") or {}).get("minutes"))
            if m is not None:
                out.setdefault(_mkey(r.get("engine"), r.get("model")), []).append({"min": float(m), "level": lv.get(p), "lag": r.get("lag_min"), "run": r.get("minutes")})
    return out


def _p95(v: list) -> float:
    v = sorted(v)
    return v[min(len(v) - 1, int(len(v) * .95))]


def limits(engine: str, model: str, pg: Optional[dict] = None) -> dict:
    """1枚に何分で知らせ、何分で止めるか。そのモデルの実績が20枚たまるまでは 5分・10分。たまったら実績の遅い方(95%)から決める"""
    v = [x["min"] for x in (_pages() if pg is None else pg).get(_mkey(engine, model)) or []][-100:]
    if len(v) < ENOUGH:
        return {"warn": WARN_MIN, "stop": STOP_MIN, "n": len(v), "learned": False}
    p = _p95(v)
    stop = round(min(20.0, max(8.0, p * 3)), 1)
    return {"warn": round(min(max(4.0, p * 1.5), stop * .7), 1), "stop": stop, "n": len(v), "learned": True}


def speed() -> list:
    """画面用: モデルごとの1枚の時間"""
    from . import ai_names
    pg, out = _pages(), []
    for k, v in pg.items():
        eng, mod = k.split("|", 1)
        m = [x["min"] for x in v]
        lag = [(x["lag"], x["run"]) for x in v if x["lag"] is not None and x["run"]]
        out.append({"code": ai_names.code(mod or eng), "n": len(m), "mid": round(statistics.median(m), 1), "p95": round(_p95(m), 1), "max": round(max(m), 1),
                    "levels": {lv: {"n": len(x), "mid": round(statistics.median(x), 1), "max": round(max(x), 1)} for lv in LEVELS if (x := [y["min"] for y in v if y["level"] == lv])},
                    "lag": round(100 * sum(a for a, _ in lag) / max(.1, sum(b for _, b in lag))) if lag else None, **{f"lim_{a}": b for a, b in limits(eng, mod, pg).items() if a != "n"}})
    return sorted(out, key=lambda x: -x["n"])


class Clock:
    """作業中の1枚ごとの時間を計る。tick() を30秒ごとに呼ぶ(ファイルを見るだけ。AIには聞かない)"""

    def __init__(self, run: dict, now: Optional[float] = None):
        self.run, self.t = run, now or time.time()             # t = 今の1枚を読み始めた時刻(前の1枚が終わった時刻)
        self.last, self.lag, self.lag1, self.said = self.t, 0.0, 0.0, False
        self.times: dict = {}
        self.lim = limits(run.get("engine") or "opencode", run.get("model") or "")

    def _open(self) -> tuple:
        """(まだ終わっていない図面, その事実ファイルを最後に書いた時刻)"""
        from . import store
        from .ai_tools import _path
        left, wrote = [], 0.0
        for p in self.run.get("pages") or []:
            if p in self.times:
                continue
            try:
                f = _path(p)
                if (store.load(f).get("extraction") or {}).get("status") == "TODO":
                    left.append(p)
                    ff = f.parent / "_作業用" / f"{p}_facts.json"
                    wrote = max(wrote, ff.stat().st_mtime if ff.exists() else 0.0)
            except (SystemExit, OSError, ValueError):
                left.append(p)                                # 移っている途中など。次の回に見る
        return left, wrote

    def done(self, ids: list, now: Optional[float] = None) -> None:
        new = [p for p in ids if p not in self.times]
        if new:
            now = now or time.time()
            for p in new:
                self.times[p] = round((now - self.t) / 60 / len(new), 1)
            self.t, self.lag1, self.said = now, 0.0, False

    def tick(self, quiet_sec: float, now: Optional[float] = None) -> tuple:
        """quiet_sec = AIが何も出していない秒数。戻り値 (知らせる文か None, 止める理由か None)"""
        now = now or time.time()
        step, self.last = now - self.last, now
        if quiet_sec >= 25:                                      # 何も出ていない = AIの返事待ち(回線・AIの会社の混雑)
            self.lag += step
            self.lag1 += step
        left, wrote = self._open()
        self.done([p for p in self.run.get("pages") or [] if p not in left and p not in self.times], now)
        if not left:
            return None, None
        m = (now - self.t) / 60
        if m < self.lim["warn"]:
            return None, None
        share = self.lag1 / 60 / m
        why = "ほとんどがAIの返事待ち(回線かAIの会社の混雑)" if share >= .6 else "AIが操作を続けている(読みにくい図面か、無駄な動き)" if share <= .3 else "返事待ちと操作が半分くらい"
        if m >= self.lim["stop"] * (1.5 if now - wrote < 120 else 1):     # 書いている最中なら、もう少し待つ
            return None, f"1枚に {m:.0f}分かかったので停止({why})"
        if not self.said:
            self.said = True
            return f"1枚に {self.lim['warn']:g}分を超えています({left[0]}。{why})。{self.lim['stop']:g}分で止めます", None
        return None, None


# ------------------------------------------------ 見張り
def runaway(run: dict, cwd: str) -> Optional[str]:
    """作業中の作業が、はっきり無駄づかいになっているか。止める理由の文か None"""
    try:
        sg = scan(_text(run.get("log") or ""))["signs"]
        lab = {k: t for k, t, _, _ in SIGNS}
        for k, lim in STOP_SIGNS.items():
            if sg.get(k, 0) >= lim:
                return f"無駄づかいの兆し: {lab[k]}({sg[k]}回)"
        eng = run.get("engine") or "opencode"
        u = usual(eng)
        if u:
            tk = tokens(eng, cwd, datetime.fromisoformat(run["started_at"]).timestamp(), None, run.get("log") or "")
            lim = u * STOP_RATIO * max(1, len(run.get("pages") or []))
            if tk and tk["new"] > lim:
                return f"トークンがふだんの{STOP_RATIO:g}倍({man(tk['new'])})"
    except Exception:  # noqa: BLE001
        pass
    return None


def held() -> set:
    """自動では頼まない図面: 24時間に3回、トークンか時間を使ったのに結果が出なかった物(枠切れは数えない)"""
    n: dict = {}
    for r in rows(HOLD_HOURS / 24):
        if r.get("kind") != "run":
            continue
        for p in r.get("done") or []:
            n.pop(p, None)
        if r.get("quota") or r.get("done") or not (((r.get("tokens") or {}).get("new") or 0) > 0 or (r.get("minutes") or 0) >= 1):
            continue
        for p in r.get("pages") or []:
            n[p] = n.get(p, 0) + 1
    return {p for p, c in n.items() if c >= HOLD_TIMES}


def by_hand(reason: str) -> bool:
    """人がボタンで頼んだ解析か(止めてある図面も読む)"""
    return str(reason or "").startswith(("今すぐ", "再解析", "再起動(", "一括修正")) or "で解析(" in str(reason or "")


_PRE: dict = {"ok": None, "at": 0.0, "why": ""}


def preflight(cwd: str, env: dict) -> Optional[str]:
    """AIに頼む前に、AIと同じ環境・同じ書き方で run.py が動くか確かめる(AIは使わない)。動かなければ理由の文。
    動いたら、見積アプリが動いている間は確かめ直さない"""
    if _PRE["ok"]:
        return None
    if _PRE["ok"] is False and time.time() - _PRE["at"] < 600:
        return _PRE["why"]
    py = "python" if sys.platform == "win32" else "python3"
    line = f'{py} "{DATA.name}/run.py" codes'
    try:
        if sys.platform == "win32":
            pre = 'pushd "' if cwd.startswith("\\\\") else 'cd /d "'
            cp = subprocess.run(f'cmd /d /s /c "{pre}{cwd}" && chcp 65001 >nul && {line}"', capture_output=True, timeout=90, env=env, stdin=subprocess.DEVNULL, creationflags=0x08000000)
        else:
            cp = subprocess.run(["sh", "-c", line], cwd=cwd, capture_output=True, timeout=90, env=env, stdin=subprocess.DEVNULL)
        out = cp.stdout.decode("utf-8", "replace")
        ok, why = cp.returncode == 0 and "process_main" in out, (cp.stderr or cp.stdout).decode("utf-8", "replace").strip().splitlines()[-1:]
    except subprocess.TimeoutExpired:
        return None                                     # 遅いだけ。止める理由にはしない
    except OSError as ex:
        ok, why = False, [str(ex)]
    _PRE.update(ok=ok, at=time.time(), why="" if ok else f"解析AIが使うコマンド(run.py)が動かないので、トークンを使う前に止めました: {(why or ['出力なし'])[0][:160]}")
    return None if ok else _PRE["why"]


# ------------------------------------------------ 前の分・画面
def backfill(runs_file: Path, cwd: str, done: dict, days: int = 60) -> int:
    """記録を始める前の作業も、AIの側に残っている記録から数えて入れる(直す前と後を比べるため)。1回だけ"""
    have = rows(days + 1)
    if any(r.get("old") == 2 for r in have):
        days = 3                                             # 前の分はもう入れた。記録に失敗して抜けた、この3日の作業だけ足す(2026-12-24)
    have = {r["started_at"] for r in have}
    n, since = 0, (datetime.now() - timedelta(days=days)).isoformat()
    try:
        for ln in runs_file.read_text(encoding="utf-8").splitlines():
            r = json.loads(ln) if ln.strip() else {}
            if r.get("event") == "end" and r.get("started_at", "") >= since and r.get("ended_at") and r["started_at"] not in have:
                add({**make(r, done.get(r["started_at"]), cwd), "app": None, "guide": None, "old": 2})
                n += 1
    except (OSError, ValueError):
        pass
    if n:
        print(f"解析AIの使った量: 前の作業 {n}回分も記録に入れました")
    return n


def days(rs: Optional[list] = None) -> dict:
    """日ごとの合計 {日: {new, cache, pages, warn, other}}"""
    out: dict = {}
    for r in rows() if rs is None else rs:
        d = out.setdefault(r["started_at"][:10], {"new": 0, "cache": 0, "pages": 0, "warn": 0, "other": 0, "unknown": 0})
        t = r.get("tokens")
        if t:
            d["new"] += t["new"]
            d["cache"] += t["cache_read"]
            if r.get("kind") != "run":
                d["other"] += t["new"]
        elif r.get("kind") == "run" and not r.get("quota") and (r.get("minutes") or 0) >= 1:
            d["unknown"] += 1
        d["pages"] += len(r.get("done") or [])
        d["warn"] += 1 if r.get("warn") else 0
    return out
