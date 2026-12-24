"""見積アプリから OpenCode(読み取りAI)を起動する。

ユーザー 2026-10-22: 「どのモデルを使うかは OpenCode に任せる。WEBアプリが取り込んだら、事前に作っておいた AGENTS.md を流し込むだけ」
  - 実行するのは config/agent.yaml の command(既定: opencode run "<依頼>")。モデルは OpenCode 側の設定のまま
  - 作業場所は「自動見積もり作成」(BASE)。正本の指示書は 【6】DATA/AGENTS.md(直下に無いので自動では読まれない。見積もり依頼.md が読ませる)
  - 依頼文は config/agent.yaml の prompt に、今回のページ一覧を差し込んで logs/ に保存し、そのファイルを読むよう伝える
    (日本語・改行をコマンドの引数に直接入れると Windows で崩れやすいため)
  - 同時に2つは動かさない。出力は logs/agent_<日時>.log、履歴は logs/agent_runs.jsonl
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import yaml

from . import ai_names, ai_order, ai_setup, ai_usage, ai_window
from .paths import BASE, CONFIG, DATA, LOGS, WORK

CFG = CONFIG / "agent.yaml"
RUNS = LOGS / "agent_runs.jsonl"
DONE_LOG = LOGS / "agent_done.jsonl"      # 作業ごとに解析し終えたページ(2026-11-25: 開始・終了・枚数を常駐モニターで追う)
CHOICE = DATA / "db" / "ai_choice.json"      # 人が「今すぐ解析」で選んだAI。起動し直しても、残りを同じAIで読むため(2026-12-24 ユーザー指示)


class _Keep(dict):
    """_STATE。engine・alt(人が選んだAI)が変わった時だけ CHOICE に控える。読み終えた・上限・枠切れで engine が消えたら控えも消す"""
    on = False                               # 見積アプリの中だけ(resume_choice で入れる)

    def __setitem__(self, k, v):
        was = self.get(k)
        super().__setitem__(k, v)
        if self.on and k in ("engine", "alt") and v != was:
            self._save()

    def update(self, *a, **kw):
        for k, v in dict(*a, **kw).items():
            self[k] = v

    def _save(self):
        try:
            if self.get("engine"):
                CHOICE.parent.mkdir(parents=True, exist_ok=True)
                CHOICE.write_text(json.dumps({"engine": self["engine"], "alt": self.get("alt"), "at": datetime.now().isoformat(timespec="seconds")}), encoding="utf-8")
            else:
                CHOICE.unlink(missing_ok=True)
        except OSError as ex:
            print(f"解析AI: 選んだAIを控えられませんでした(解析は続けます): {ex}")


_STATE: dict = _Keep(proc=None, run=None)
_LOCK = threading.Lock()



def _dec(raw: bytes) -> str:
    """ログの文字を読む。OpenCode の出力は UTF-8 だが、AIが動かした python などが Windows の文字コード(cp932)で
    書いた行が混ざる → 行ごとに UTF-8 で読めなければ cp932 で読む(進捗の文字化け対策。2026-10-30)"""
    out = []
    for line in raw.split(b"\n"):
        try:
            out.append(line.decode("utf-8"))
        except UnicodeDecodeError:
            try:
                out.append(line.decode("cp932"))
            except UnicodeDecodeError:
                out.append(line.decode("utf-8", errors="replace"))
    return "\n".join(out)

def config() -> dict:
    c = yaml.safe_load(CFG.read_text(encoding="utf-8")) if CFG.exists() else {}
    c = {"enabled": True, "command": "opencode", "args": ["run"], "auto_after_ingest": True, "prompt": "", **(c or {})}
    if c.get("model_auto", True):                # 人がモデルを選ぶまでは、学習に使わない・保存しないモデルを使う(2026-12-19 ユーザー指示)
        rec = recommended_model(c)
        if rec:
            c["model"] = rec
    return ai_order.overlay(c)


# ---- 学習・保存のしかた(OpenCode Zen の説明 https://opencode.ai/docs/en/zen/ の Privacy。2026-12-19 時点。config/agent.yaml の privacy で直せる)
_PRIV_LABEL = {"zero": "学習に使わない・保存しない", "no_train": "学習に使わない・30日保存", "review": "学習に使わない・保存して確認される",
               "train": "学習に使われる", "trial": "試用のみ(機密データ不可)"}


def privacy_of(model: str, cfg: Optional[dict] = None) -> str:
    """'zero' / 'no_train' / 'review' / 'train' / 'trial' / ''(分からない)"""
    pv = ((cfg if cfg is not None else (yaml.safe_load(CFG.read_text(encoding="utf-8")) if CFG.exists() else {}) or {}).get("privacy") or {})
    for level, names in pv.items():
        if any(model == n or model == f"opencode/{n}" for n in (names or [])):
            return level
    return ""


def privacy_label(model: str, cfg: Optional[dict] = None) -> str:
    return _PRIV_LABEL.get(privacy_of(model, cfg), "")


def recommended_model(cfg: dict) -> Optional[str]:
    """推奨のモデル: 学習に使わない・保存しない(zero)で、図面(画像)を読めて、今の OpenCode の一覧にある物。privacy の zero の上から順"""
    cat = opencode_catalog()
    zero = [n if n.startswith("opencode/") else f"opencode/{n}" for n in ((cfg.get("privacy") or {}).get("zero") or [])]
    if not cat:                                   # OpenCode の一覧が読めない時は、説明書どおり先頭(DeepSeek V4.1 Flash 1214 無料版。画像○)を使う(2026-12-20)
        return zero[0] if zero else None
    for m in zero:
        c = cat.get(m) or {}
        if c.get("image") and c.get("tools", True) and not c.get("deprecated"):
            return m
    return None


def ai_env(env: Optional[dict] = None) -> dict:
    """解析AIに渡す環境。見積アプリを動かしている Python を PATH の先頭に置く(2026-12-24)。
    持ち運び版の Python だけの PC では、`python` が Microsoft Store の案内用の空のコマンドになり、run.py を使えない解析AIが
    python を探し回って、1枚に10分以上とたくさんのトークンを使っていた"""
    env = dict(env or os.environ)
    d = Path(sys.executable).parent
    if (d / ("python.exe" if sys.platform == "win32" else "python3")).exists():
        k = next((x for x in env if x.upper() == "PATH"), "PATH")
        env[k] = str(d) + os.pathsep + str(env.get(k) or "")
    return env


def find_command(cfg: Optional[dict] = None) -> Optional[str]:
    cfg = cfg or config()
    return _resolve_cmd(str(cfg.get("command") or "opencode"))


def _resolve_cmd(cmd: str) -> Optional[str]:
    """コマンドの場所。設定に書いたフルパスが無いPC(別のPCで初期設定した時など)は、名前で PATH・よく入る場所を探す(2026-12-19)"""
    p = Path(os.path.expandvars(cmd))
    if p.is_absolute() or ("/" in cmd or "\\" in cmd):
        if p.exists():
            return str(p)
        cmd = p.stem                                  # 例: C:\Users\だれか\AppData\Local\agy\bin\agy.exe → agy
    w = shutil.which(cmd)
    if w:
        return w
    if sys.platform == "win32":
        home, la, ad = Path.home(), Path(os.environ.get("LOCALAPPDATA", "")), Path(os.environ.get("APPDATA", ""))
        from .paths import BASE as _B, DATA as _D
        for c in (_D / "runtime" / cmd / f"{cmd}.exe", _B / "runtime" / cmd / f"{cmd}.exe", la / "agy" / "bin" / f"{cmd}.exe", la / "Programs" / "OpenAI" / "Codex" / "bin" / f"{cmd}.exe", ad / "npm" / f"{cmd}.cmd", home / ".local" / "bin" / f"{cmd}.exe",
                  home / ".opencode" / "bin" / f"{cmd}.exe"):
            if str(c) and c.exists():
                return str(c)
    return None


COLLECT = None            # app.py が入れる: 解析AIの事実ファイルの取り込み(ほかの書き込みと重ならないように)


def _write_run(rec: dict) -> None:
    LOGS.mkdir(parents=True, exist_ok=True)
    with RUNS.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
ACTION = re.compile(r"^\s*([→←$✱⚙%|•])\s*(.+)")     # opencode run のログで道具を使った行(→ Read / ← Write / $ コマンド …)
_DONE_CACHE: dict = {"key": None, "at": 0.0, "val": None}


def _pid_alive(pid: Optional[int]) -> bool:
    """アプリを起動し直した後でも、前に起動した OpenCode がまだ動いているか(Windows は os.kill を使うと止めてしまうので使わない)。"""
    if not pid:
        return False
    if sys.platform == "win32":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, int(pid))          # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(ok) and code.value == 259              # STILL_ACTIVE
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


_SEEN: dict = {}


def _idle_sec(lp: Path) -> int:
    """ログが最後に増えてから何秒か。Windows/NAS では書き込み中のファイルの更新日時が変わらないので、大きさの変化を見張る。"""
    size, now = lp.stat().st_size, time.time()
    prev = _SEEN.get(str(lp))
    if prev is None:
        _SEEN[str(lp)] = (size, min(now, max(lp.stat().st_mtime, now - 5)))   # 初めて見た時は「今さっき動いた」扱い(更新日時があてにならないため)
    elif prev[0] != size:
        _SEEN[str(lp)] = (size, now)
    return int(now - _SEEN[str(lp)][1])


def _page_json(page_id: str) -> Path:
    return WORK / page_id.rsplit("_p", 1)[0] / f"{page_id}.json"


def _pages_done(run: dict) -> dict:
    """今回の対象ページのうち、AIが書き終えた(extraction.status が TODO でなくなった)数。20秒に1回だけ数える(NAS の負担を減らす)。"""
    pages = run.get("pages") or []
    key = (run.get("started_at"), len(pages))
    now = time.time()
    if _DONE_CACHE["key"] == key and now - _DONE_CACHE["at"] < 20:
        return _DONE_CACHE["val"]
    done, last = 0, None
    for pid in pages:
        try:
            d = json.loads(_page_json(pid).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if (d.get("extraction") or {}).get("status") not in (None, "TODO"):
            done += 1
            last = pid
    val = {"done": done, "total": len(pages), "last_page": last}
    _DONE_CACHE.update(key=key, at=now, val=val)
    return val


_SLOW = {"at": 0.0, "val": None}
_TODO = {"at": 0.0, "val": None}


def _slow_info(cfg: dict) -> dict:
    """モデル一覧・LM Studio の確認(時間がかかる)は60秒に1回だけ。進捗画面がすぐ出るように"""
    now = time.time()
    if _SLOW["val"] is None or now - _SLOW["at"] > 60:
        ms = all_models(cfg)
        _SLOW.update(at=now, val={"models": ms, "catalog": {m: {**model_info(m), "privacy": privacy_of(m, cfg), "privacy_label": privacy_label(m, cfg)} for m in ms},
                                  "recommended": recommended_model(cfg), "model_auto": bool(cfg.get("model_auto", True)),
                                  "zero_models": [n if n.startswith("opencode/") else f"opencode/{n}" for n in ((cfg.get("privacy") or {}).get("zero") or [])],
                                  "lmstudio_on": bool(lmstudio_models(cfg)), "lmstudio_last": _last_lm_event()})
    return _SLOW["val"]


_TODO_FILES: dict = {}       # パス -> ((更新時刻, 大きさ), TODOか)


def _todo_left() -> Optional[int]:
    """【2】の TODO 全体の残り(今回の分だけでなく)。20秒に1回だけ数える"""
    now = time.time()
    if _TODO["val"] is None or now - _TODO["at"] > 20:
        try:
            # 2026-12-21: 前は20秒ごとに【2】の JSON を全部読み直していた(NAS が重くなる)。変わったファイルだけ読み直す
            from . import store
            seen, n = set(), 0
            for p in store.iter_json("work"):
                k = str(p)
                seen.add(k)
                try:
                    st = p.stat()
                    sig = (st.st_mtime_ns, st.st_size)
                except OSError:
                    continue
                c = _TODO_FILES.get(k)
                if not c or c[0] != sig:
                    try:
                        c = (sig, (store.load(p).get("extraction") or {}).get("status") == "TODO")
                    except Exception:  # noqa: BLE001
                        continue
                    _TODO_FILES[k] = c
                n += 1 if c[1] else 0
            for k in [k for k in _TODO_FILES if k not in seen]:
                _TODO_FILES.pop(k, None)
            _TODO.update(at=now, val=n)
        except Exception:  # noqa: BLE001
            pass
    return _TODO["val"]


def ai_info(cfg: Optional[dict] = None, running_run: Optional[dict] = None) -> dict:
    """今どのAIで動いているか・次に使うAI・代わりのAIの状態(常駐モニターの解析AIの一番上。2026-11-26)"""
    cfg = cfg or config()
    alt = _alt(cfg)
    gc = cfg.get(alt) or {}
    return {"now": (running_run or {}).get("engine") if running_run else None,
            "now_model": (running_run or {}).get("model") if running_run else None, "now_code": ai_names.code((running_run or {}).get("model")) if running_run else None,
            "selected": alt if _STATE.get("engine") else (next_ai(cfg) or "opencode"), "always": False,
            "alt": alt, "alt_label": ai_order.LABEL[alt],
            "alt_found": bool(find_claude(cfg)), "alt_today": gemini_used_today() if alt == "gemini" else None,
            "alt_limit": int(gc.get("daily_runs") or 0) if alt == "gemini" else None,
            "opencode_model": cfg.get("model") or "",
            "alt_rest_until": (datetime.fromtimestamp(_gem_off_until()).strftime("%m/%d %H:%M")
                               if _gem_off_until() > time.time() else None),
            "cost": gem_cost_summary() if (cfg.get("gemini") or {}).get("command") else None,
            "alts": [{"key": k, "label": lb, "found": bool(find_claude(cfg, k)), "login": _logged_in(k), "today": alt_used_today(k),
                      "limit": int((cfg.get(k) or {}).get("daily_runs") or 0), "running": bool(running_run and running_run.get("engine") == k)}
                     for k, lb in ai_order.LABEL.items() if k != "opencode"]}


def use_opencode(why: str = "") -> dict:
    """次からは OpenCode で解析する(代わりのAIをやめる)"""
    was = _STATE.get("engine")
    _STATE["engine"] = None
    _STATE["alt"] = None
    _ASK["pending"] = False
    if was:
        print(f"解析AI: 次からは OpenCode で解析します({why})")
    return {"ok": True, "message": "次からは OpenCode で解析します" + ("(今動いている作業は終わるまでそのまま)" if status(lite=True).get("running") else "")}


def status(lite: bool = False) -> dict:
    """今の状態と最後の実行。作業中は「いま何をしているか」「最後に動いたのは何秒前か」「何ページ終わったか」も返す。"""
    cfg = config()
    with _LOCK:
        proc, run = _STATE["proc"], _STATE["run"]
        running = bool(proc and proc.poll() is None)
    last = run
    if not last and RUNS.exists():
        lines = [l for l in RUNS.read_text(encoding="utf-8").splitlines() if l.strip()]
        last = json.loads(lines[-1]) if lines else None
        if last and last.get("event") == "start" and _pid_alive(last.get("pid")):
            running = True                                  # アプリを起動し直す前に始めた作業がまだ続いている
    tail, error_summary, actions, idle, latest = "", None, [], None, ""
    content = ""
    if last and last.get("log"):
        lp = DATA / last["log"]
        if lp.exists():
            with open(lp, "rb") as fh:                     # 後ろの方だけ読む(長いログを毎回全部読むと遅い)
                size = fh.seek(0, 2)
                fh.seek(max(0, size - 60000))
                raw = fh.read()
            content = _ANSI.sub("", _dec(raw)).replace("\r", "")
            tail = content[-15000:]                         # 進捗ページで「何を考えていたか」が追えるように多めに
            log_lines = [l.strip() for l in content.splitlines() if l.strip()]
            if log_lines:
                error_summary = log_lines[-1]
                latest = log_lines[-1][:160]                # 画面に出す「いちばん新しいログの1行」
            actions = [m.group(1) + " " + m.group(2)[:140] for l in content.splitlines() if (m := ACTION.match(l))][-6:]
            idle = _idle_sec(lp)
    stall = int(cfg.get("stall_sec") or 300)
    progress = _pages_done(last) if last and running else None
    if running:
        state = "stalled" if idle is not None and idle > stall else "working"
    else:
        state = "error" if last and last.get("returncode") not in (None, 0) else "idle"
    if progress is not None:
        progress = dict(progress, todo_left=_todo_left())
    quota = None if running else _quota_info(last, content)
    base = {"running": running, "state": state, "last": last, "log_tail": "" if lite else tail, "quota": quota,
            "todo_left": _todo_left(), "stopped_by_user": not running and stopped_by_user(last),
            "error_summary": error_summary if state == "error" else None,
            "actions": actions, "latest": latest, "idle_sec": idle, "stall_sec": stall, "progress": progress,
            "model": cfg.get("model") or "(OpenCode の設定のまま)", "command_found": find_command(cfg),
            "ai": ai_info(cfg, last if running else None)}
    try:                                       # 解析AIを起動する前の準備中(【2】を数えている。2026-11-19)
        from . import store as _st
        if _st.PREP.get("active") and not running:
            base["prep"] = dict(_st.PREP)
    except Exception:  # noqa: BLE001
        pass
    try:                                       # モデル一覧の変化・今のモデルが使えるか(アプリが1日1回確かめる。2026-11-19)
        from . import model_watch
        base["model_notice"] = model_watch.notice()
        if not lite:
            base["model_watch"] = model_watch.view()
    except Exception:  # noqa: BLE001
        pass
    if lite:                                   # 一覧の下の1行用(モデル一覧や LM Studio の確認はしない)
        return base
    slow = _slow_info(cfg)
    return {**base, **slow, "log_tail": tail,
            "codes": {m: ai_names.code(m) for m in [str(cfg.get("model") or ""), *slow["models"], *slow["zero_models"]] if m},   # 画面に出す略称(2026-12-22)
            "error_summary": error_summary if state == "error" else None,
            "actions": actions, "latest": latest, "idle_sec": idle, "stall_sec": stall, "progress": progress,
            "enabled": bool(cfg.get("enabled")), "auto_after_ingest": bool(cfg.get("auto_after_ingest")),
            "command_found": find_command(cfg), "model": cfg.get("model") or "(OpenCode の設定のまま)",
            "max_minutes": cfg.get("max_minutes"), "variant": variant_of(cfg),
            "lmstudio_preparing": _STATE.get("preparing"), "fallback_after_sec": cfg.get("fallback_after_sec"),
            "waiting_model": bool(running and last and last.get("log") and not _log_started(DATA / last["log"]))}


_RESET_PATTERNS = [
    # 「次のリセット」が分かる書き方(OpenCode・各社APIのエラー文)。見つかれば時刻にして出す
    (r"(?:reset|resets|リセット)[^0-9]{0,30}(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)", "iso"),
    (r"(?:try again|retry)[^0-9]{0,20}in\s+(\d+(?:\.\d+)?)\s*(s|sec|second|seconds|m|min|minute|minutes|h|hour|hours)\b", "rel"),
    (r"retry[-_ ]after[\"':\s]+(\d+)", "sec"),
    (r"retry in\s+((?:\d+\s*[dhms]\s*)+)", "dhms"),       # OpenCode: "Free usage exceeded, subscribe to Go [retry in 15h 9m attempt #1]"
]
_QUOTA_WORDS = ("usage exceeded", "subscribe to go", "rate limit", "rate_limit", "quota", "429", "too many requests", "insufficient", "usage limit", "limit exceeded",
                "UnknownError", "Unexpected server error", "上限")


def _opencode_log_dir() -> Path:
    import os
    base = os.environ.get("XDG_DATA_HOME")
    return (Path(base) if base else Path.home() / ".local" / "share") / "opencode" / "log"


def _opencode_log_text(since=None, limit: int = 300_000) -> str:
    """OpenCode 自身のログ(~/.local/share/opencode/log)の、今回の実行以降の後ろの方。
    「Free usage exceeded … retry in 15h 9m」は opencode run の出力には出ず、こちらにだけ残る事がある(2026-10-29)"""
    try:
        d = _opencode_log_dir()
        if not d.is_dir():
            return ""
        t0 = 0.0
        if since:
            t0 = (datetime.fromisoformat(since) if isinstance(since, str) else datetime.fromtimestamp(float(since))).timestamp() - 5
        files = sorted((f for f in d.glob("*.log") if f.stat().st_mtime >= t0), key=lambda f: f.stat().st_mtime)[-2:]
        out = []
        for f in files:
            with open(f, "rb") as fh:
                size = fh.seek(0, 2)
                fh.seek(max(0, size - limit))
                out.append(_dec(fh.read()))
        txt = "\n".join(out)
        return _lines_since(txt, t0) if t0 else txt
    except Exception:  # noqa: BLE001
        return ""


_TS_RE = re.compile(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:\.\d+)?(Z|[+-]\d{2}:?\d{2})?")


def _lines_since(txt: str, t0: float) -> str:
    """OpenCode のログのうち、時刻が t0 以降の行だけ(同じファイルに前の日の行が残っていても拾わない。2026-12-10:
    11/26 の deepseek のエラー行で muse の解析を「無料枠切れ」と誤って止めた)。時刻の無い行は、直前の時刻の付いた行に従う"""
    from datetime import timezone
    keep, out = False, []
    for ln in txt.splitlines():
        m = _TS_RE.search(ln[:200])
        if m:
            try:
                dt = datetime.fromisoformat(f"{m.group(1)}T{m.group(2)}")
                z = m.group(3)
                if z == "Z":
                    ts = dt.replace(tzinfo=timezone.utc).timestamp()
                elif z:
                    ts = datetime.fromisoformat(f"{m.group(1)}T{m.group(2)}{z if ':' in z else z[:3] + ':' + z[3:]}").timestamp()
                else:
                    ts = dt.timestamp()                    # 時差の印が無い時は、このPCの時刻とみなす
                keep = ts >= t0
            except ValueError:
                pass
        if keep:
            out.append(ln)
    return "\n".join(out)


def _oc_evidence(since) -> str:
    """止まった時の OpenCode 自身のログの要点(エラー・リトライ・上限の行)。実行記録とコンソールに残して、原因を後から見られるようにする"""
    txt = _ANSI.sub("", _opencode_log_text(since, 120_000))
    keys = ("error", "retry", "exceed", "429", "limit", "timeout", "unauthor", "401", "403", "5xx", "500", "502", "503", "504", "refused", "denied")
    lines = [re.sub(r"\s+", " ", l).strip() for l in txt.splitlines() if any(k in l.lower() for k in keys)]
    if not lines:
        return ""
    return " | ".join(dict.fromkeys(l[:160] for l in lines[-6:]))[:600]


def _quota_hit(text: str) -> Optional[str]:
    """無料枠・使用量の上限に当たったら、その行を返す"""
    import re as _re
    m = _re.search(r"[^\n]*(?:usage exceeded|subscribe to go|rate limit exceeded|quota exceeded|quota reached|too many requests|resource_exhausted|exhausted your capacity|usage limit reached|limit reached|(?:hit|reached) your [^\n·.]{0,40}limit|hit your limit|credit balance is too low)[^\n]*", text or "", _re.I)
    return m.group(0).strip()[:400] if m else None


def _quota_info(last: Optional[dict], content: str) -> Optional[dict]:
    """解析AIが止まった理由が「AIの使用量(トークン)の上限」らしい時: 次のリセット時刻が分かればそれ、分からなければ「本日のAIトークン終了」"""
    if not last or last.get("event") == "start":
        return None
    txt = "\n".join(x for x in (last.get("quota_text") or "", content or "",
                                 _opencode_log_text(last.get("started_at")) if last.get("engine") in (None, "opencode") else "") if x)
    rc = last.get("returncode")
    if rc in (0, None) and not last.get("no_response"):
        return None
    if not (last.get("no_response") or any(w.lower() in txt.lower() for w in _QUOTA_WORDS)):
        return None
    import re as _re
    reset = None
    for pat, kind in _RESET_PATTERNS:
        m = _re.search(pat, txt, _re.I)
        if not m:
            continue
        try:
            if kind == "iso":
                dt = datetime.fromisoformat(m.group(1).replace("Z", "+00:00").replace(" ", "T"))
                reset = (dt.astimezone() if dt.tzinfo else dt).replace(tzinfo=None)
            elif kind == "rel":
                n, u = float(m.group(1)), m.group(2).lower()
                sec = n * (3600 if u.startswith("h") else 60 if u.startswith("m") else 1)
                ended = datetime.fromisoformat(last.get("ended_at")) if last.get("ended_at") else datetime.now()
                reset = ended + timedelta(seconds=sec)
            elif kind == "dhms":
                sec = 0.0
                for n, u in _re.findall(r"(\d+)\s*([dhms])", m.group(1)):
                    sec += float(n) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[u]
                seen = last.get("quota_seen_at") or last.get("ended_at")
                reset = (datetime.fromisoformat(seen) if seen else datetime.now()) + timedelta(seconds=sec)
            else:
                ended = datetime.fromisoformat(last.get("ended_at")) if last.get("ended_at") else datetime.now()
                reset = ended + timedelta(seconds=float(m.group(1)))
        except (ValueError, TypeError):
            reset = None
        if reset:
            break
    if reset:
        return {"reset_at": reset.isoformat(timespec="minutes"), "kind": "limit",
                "message": f"次のAIトークンのリセット: {reset:%m/%d %H:%M}" + ("(もうリセット済み。図面解析を押してください)" if reset <= datetime.now() else "")}
    hit = _quota_hit(txt)                    # 上限と書いてある行があれば「上限」。無ければ ただ応答が無いだけ(上限とは限らない。2026-11-19)
    if hit:
        return {"reset_at": None, "kind": "limit", "message": f"AIの使用量の上限に当たりました(戻る時刻は不明)"}
    return {"reset_at": None, "kind": "noresp", "message": "解析AIが応答しません",        # 文言はユーザー指示(2026-11-19)
            "evidence": (last.get("oc_log") or "")[:200]}


def _kill_tree(pid: int) -> None:
    """OpenCode と、それが立てた子プロセス(サブエージェント等)をまとめて止める。"""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=0x08000000)
    else:
        import signal
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
        except OSError:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass


def stop(by: str = "ボタン") -> dict:
    """図面解析(OpenCode)を止める。書き終えたページはそのまま残り、次の「図面解析」で TODO のページから続きを読む。"""
    with _LOCK:
        proc, run = _STATE["proc"], _STATE["run"]
    pid = None
    if proc and proc.poll() is None:
        pid = proc.pid
    else:
        st = status()
        if st.get("running") and st.get("last"):
            pid = st["last"].get("pid")           # アプリを起動し直す前に始めた作業
            run = st["last"]
    if not pid:
        return {"stopped": False, "message": "動いている図面解析はありません"}
    _kill_tree(int(pid))
    if run is not None:
        run["stopped"] = f"{by}で停止({datetime.now():%H:%M})"
        if not (proc and proc.pid == pid):        # 前の起動分は終了の記録を自分で書く
            _write_run({**run, "ended_at": datetime.now().isoformat(timespec="seconds"), "returncode": -1, "event": "end"})
            print(f"解析AI 作業停止: {run['stopped']}")
    return {"stopped": True, "message": "図面解析を止めました。読み終えたページは残っています(次回は続きから)"}


_LM_CACHE: dict = {}
LOCAL_CFG = CONFIG / "opencode_local.json"     # LM Studio を OpenCode に教える設定(OPENCODE_CONFIG で渡す。OpenCode 全体の設定は変えない)


def lmstudio_models(cfg: Optional[dict] = None) -> list[str]:
    """LM Studio のローカルサーバーにあるモデル(lmstudio/<id>)。サーバーが止まっていれば空。"""
    cfg = cfg or config()
    lm = cfg.get("lmstudio") or {}
    if not lm.get("enabled"):
        return []
    import urllib.request
    url = str(lm.get("base_url") or "http://127.0.0.1:1234/v1").rstrip("/") + "/models"
    c = _LM_CACHE.get(url)
    if c and time.time() - c[0] < 30:                # 30秒は覚えておく(進捗ページが5秒ごとに聞くため)
        return c[1]
    try:
        with urllib.request.urlopen(str(lm.get("base_url") or "http://127.0.0.1:1234/v1").rstrip("/") + "/models", timeout=2) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception:  # noqa: BLE001  LM Studio が起動していない
        _LM_CACHE[url] = (time.time(), [])
        return []
    ids = [m.get("id") for m in data.get("data") or [] if m.get("id") and "embed" not in m.get("id", "").lower()]
    out = [f"lmstudio/{i}" for i in ids]
    _LM_CACHE[url] = (time.time(), out)
    return out


def _lms_home() -> Path:
    ptr = Path.home() / ".lmstudio-home-pointer"
    try:
        h = Path(ptr.read_text(encoding="utf-8").strip())
        if h.exists():
            return h
    except OSError:
        pass
    return Path.home() / ".lmstudio"


def lmstudio_downloaded() -> dict:
    """ダウンロード済みの LM Studio モデル { "lmstudio/<id>": "<提供元>/<フォルダ>" }(サーバーが止まっていても分かる)。"""
    out = {}
    root = _lms_home() / "models"
    try:
        for pub in root.iterdir():
            for d in (pub.iterdir() if pub.is_dir() else []):
                if d.is_dir() and any(f.suffix.lower() == ".gguf" and not f.name.lower().startswith("mmproj") for f in d.iterdir()):
                    mid = d.name.lower().replace("-gguf", "").replace("_gguf", "")
                    if "embed" not in mid:
                        out[f"lmstudio/{mid}"] = f"{pub.name}/{d.name}"
    except OSError:
        pass
    return out


def _lms_exe() -> Optional[str]:
    for c in (_lms_home() / "bin" / ("lms.exe" if sys.platform == "win32" else "lms"), ):
        if c.exists():
            return str(c)
    return shutil.which("lms")


def _last_lm_event() -> Optional[dict]:
    if not RUNS.exists():
        return None
    try:
        for l in reversed(RUNS.read_text(encoding="utf-8").splitlines()[-30:]):
            d = json.loads(l)
            if d.get("event") == "lmstudio":
                return d
    except (OSError, ValueError):
        pass
    return None


def lmstudio_prepare(model: str, cfg: Optional[dict] = None) -> tuple[bool, str]:
    """LM Studio のサーバーを起動し、モデルを読み込む(まだなら)。読み込んだモデルは <id> の名前で呼べる。"""
    cfg = cfg or config()
    mid = model.split("/", 1)[1]
    _LM_CACHE.clear()
    if f"lmstudio/{mid}" in lmstudio_models(cfg):
        return True, "読み込み済み"
    lms = _lms_exe()
    path = lmstudio_downloaded().get(model)
    if not lms or not path:
        return False, "LM Studio のコマンド(lms)かモデルが見つかりません。LM Studio でサーバーを起動しモデルを読み込んでください"
    flags = 0x08000000 if sys.platform == "win32" else 0
    run = lambda a, t: subprocess.run([lms, *a], capture_output=True, text=True, timeout=t, creationflags=flags)  # noqa: E731
    try:
        run(["server", "start"], 120)
        ctx = str((cfg.get("lmstudio") or {}).get("context_length") or 32768)
        r = run(["load", path, "--identifier", mid, "--context-length", ctx, "-y"], 900)
    except (OSError, subprocess.TimeoutExpired) as ex:
        return False, f"LM Studio の準備に失敗: {ex}"
    _LM_CACHE.clear()
    if f"lmstudio/{mid}" in lmstudio_models(cfg):
        return True, "サーバーを起動してモデルを読み込みました"
    return False, "LM Studio でモデルを読み込めませんでした: " + ((r.stderr or r.stdout or "").strip()[-300:])


def _write_local_config(cfg: dict, models: list[str]) -> Optional[Path]:
    lm = cfg.get("lmstudio") or {}
    ids = [m.split("/", 1)[1] for m in models if m.startswith("lmstudio/")]
    if not ids:
        return None
    LOCAL_CFG.write_text(json.dumps({"$schema": "https://opencode.ai/config.json", "provider": {"lmstudio": {
        "npm": "@ai-sdk/openai-compatible", "name": "LM Studio (local)",
        "options": {"baseURL": str(lm.get("base_url") or "http://127.0.0.1:1234/v1")},
        "models": {i: {"name": i} for i in ids}}}}, ensure_ascii=False, indent=1), encoding="utf-8")
    return LOCAL_CFG


_CAT: dict = {"at": 0.0, "val": {}}


def opencode_catalog() -> dict:
    """OpenCode が持っているモデルの一覧(~/.cache/opencode/models.json)から、無料モデルの {id: {efforts, image, deprecated}}。"""
    if time.time() - _CAT["at"] < 300:
        return _CAT["val"]
    out: dict = {}
    try:
        from .model_watch import _models_file          # 版によって置き場所が違う(2026-12-20)
        mf = _models_file()
        d = json.loads(mf.read_text(encoding="utf-8")) if mf else {}
        for mid, m in ((d.get("opencode") or {}).get("models") or {}).items():
            if not mid.endswith("-free"):
                continue
            eff = next((o.get("values") for o in m.get("reasoning_options") or [] if o.get("type") == "effort"), None) or []
            out[f"opencode/{mid}"] = {"efforts": eff, "image": "image" in ((m.get("modalities") or {}).get("input") or []),
                                      "deprecated": m.get("status") == "deprecated", "tools": bool(m.get("tool_call"))}
    except (OSError, ValueError):
        pass
    _CAT.update(at=time.time(), val=out)
    return out


def ai_dir(cfg: Optional[dict] = None) -> Path:
    """解析AIを動かす場所。agent.yaml の ai_workdir(例 Z:\\自動見積もり作成)がこのPCで開ければそこ、無ければ BASE(\\NAS\…)。
    NAS のアドレス(UNC)を cmd・AI に渡さないため(2026-11-19 ユーザー指示)"""
    w = str((cfg or config()).get("ai_workdir") or "").strip()
    if w:
        try:
            p = Path(w)
            if (p / DATA.name / "run.py").exists():
                return p
        except OSError:
            pass
    return BASE


def model_info(model: str) -> dict:
    return opencode_catalog().get(model) or {}


def all_models(cfg: Optional[dict] = None) -> list[str]:
    cfg = cfg or config()
    if cfg.get("all_free_models"):
        cat = opencode_catalog()
        rest = sorted((m for m in cat if cat[m].get("tools")), key=lambda m: (not cat[m]["image"], m))
        cfg = {**cfg, "models": list(dict.fromkeys(list(cfg.get("models") or []) + rest))}
    lm = list(lmstudio_models(cfg)) + (list(lmstudio_downloaded()) if (cfg.get("lmstudio") or {}).get("enabled") else [])
    cat, cur = opencode_catalog(), str(cfg.get("model") or "")
    # 終了予定のモデルは候補に出さない(今のモデルだけは残す。2026-11-19 ユーザー指示)
    # 今使っているモデルは必ず候補に入れる(一覧に無いと、画面の選択が別のモデルを指したまま実行と食い違う。2026-12-20 ユーザー指摘)
    return [m for m in dict.fromkeys(([cur] if cur else []) + list(cfg.get("models") or []) + lm) if m == cur or not (cat.get(m) or {}).get("deprecated")]


def _log_started(lp: Path) -> bool:
    """OpenCode が最初の1行(> build · モデル名)より先に進んだか。"""
    try:
        txt = _ANSI.sub("", lp.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return False
    lines = [l for l in txt.splitlines() if l.strip() and not l.strip().startswith("> build")]
    return bool(lines)


def set_model(model: str, by_user: bool = True) -> None:
    """config/agent.yaml の model: 行だけを書き換える(ほかの行・コメントはそのまま)。人が選んだ時は model_auto: false(推奨に戻さない)"""
    t = CFG.read_text(encoding="utf-8")
    t2, n = re.subn(r"^model:.*$", f"model: {model}", t, count=1, flags=re.M)
    if not n:
        t2 = t.rstrip("\n") + f"\nmodel: {model}\n"
    if by_user:
        t2, n2 = re.subn(r"^model_auto:[^\n#]*", "model_auto: false".ljust(30), t2, count=1, flags=re.M)
        if not n2:
            t2 = t2.rstrip("\n") + "\nmodel_auto: false             # 人がモデルを選んだ(推奨のモデルに自動で戻さない)\n"
    CFG.write_text(t2, encoding="utf-8")


_NO_VARIANT: set = set()     # 考える深さを受け付けなかったモデル(アプリが動いている間だけ覚える)


def variant_of(cfg: dict) -> str:
    """考える深さ。空 = medium(前の版が、別の理由のエラーを「深さを知らない」と間違えて空に書き換えていた。2026-12-24)。default = モデルの既定(人が選んだ時)"""
    v = str(cfg.get("variant") or "medium")
    return "" if v == "default" or str(cfg.get("model") or "") in _NO_VARIANT else v


def set_variant(v: str) -> None:
    v = v or "default"
    t = CFG.read_text(encoding="utf-8")
    t2, n = re.subn(r"^variant:[^\n#]*", f"variant: {v}".ljust(30), t, count=1, flags=re.M)
    CFG.write_text(t2 if n else t.rstrip("\n") + f"\nvariant: {v}\n", encoding="utf-8")


def restart(model: Optional[str] = None, by: str = "ボタン", variant: Optional[str] = None) -> dict:
    """止めて(動いていれば)、モデルを切り替えて、読み取り待ちのページで起動し直す。"""
    if variant is not None:
        set_variant(variant)
    if model:
        if model not in all_models():
            return {"started": False, "message": f"候補に無いモデルです: {model}"}
        set_model(model)
    if status().get("running"):
        stop(f"{by}(再起動)")
        time.sleep(1.5)
    from . import store
    store.PREP.update(active=True, step="解析待ちの図面を数えています", done=0, total=0)
    try:
        todo = store.todo_pages()
    finally:
        store.PREP["active"] = False
    if not todo:
        return {"started": False, "message": "読み取り待ちのページはありません"}
    return start(f"再起動({config().get('model')})", todo)


def _prepare_pages(store, cfg: dict, pages: Optional[list], reason: str) -> list:
    """起動前の準備: 【2】の見回り → 解析待ちを優先・古い順に並べる → 今回渡す数ページ。NASを読むのはそれぞれ1回だけ(2026-11-19)"""
    back = store.sweep()["back"]                     # 戻されたページを TODO に・済んだページを【3】へ
    ordered = store.todo_pages()                     # 優先 → 取り込みが古い順(2026-10-23)
    if pages is None:                                # 対象を決めておく(終わった後に【3】へ移すフォルダを絞るため)
        pages = ordered
    else:
        pages = list(dict.fromkeys(list(pages) + (back or [])))
    pos = {pg: k for k, pg in enumerate(ordered)}
    pages = sorted((pg for pg in pages if pg in pos), key=pos.get)    # 【2】に読み取り待ち(TODO)が無ければ、解析AIには何も頼まない(2026-10-28)
    store.PREP.update(step="優先の一覧を書いています", done=0, total=0)
    store.write_priority_queue()
    if not pages:
        print(f"解析AI: 【2】に読み取り待ちが無いので起動しません({reason})")
        return []
    if not ai_usage.by_hand(reason):
        hold = ai_usage.held() & set(pages)
        if hold:
            print(f"[!] 解析AI: 何度頼んでも結果が出ない図面は、自動では頼みません(トークンを使い続けないため): {', '.join(sorted(hold))}。もう一度読む時は、常駐モニターの「今すぐ解析」を押してください")
            pages = [pg for pg in pages if pg not in hold]
            if not pages:
                return []
    n = int(cfg.get("batch_pages") or 0)             # 1回に渡すのは数ページだけ(全部の画像を先に読んで何も書かないまま止まるのを防ぐ。残りは自動で続ける)
    return pages[:n] if n > 0 and len(pages) > n else pages


def _later(sec: float, fn) -> None:
    """少し後に続きを始める。その間は between() が True(自動更新が割り込まない)"""
    _STATE["after"] = time.time() + sec

    def go():
        try:
            fn()
        finally:
            _STATE["after"] = 0
    threading.Timer(sec, go).start()


def between() -> bool:
    """作業と作業の合間(結果の取り込み中・続きを始めるところ)か。長くても10分で外れる"""
    from . import store
    return bool(store.PREP.get("active")) or time.time() - (_STATE.get("after") or 0) < 600


def resume_choice() -> Optional[str]:
    """起動時: 前に人が選んだAIで読んでいる途中だったら、残りも同じAIで続ける(1日前まで。人が止めた時は続けない)"""
    _STATE.on = True
    try:
        d = json.loads(CHOICE.read_text(encoding="utf-8"))
        old = datetime.fromisoformat(d["at"]) < datetime.now() - timedelta(days=1)
        alt = d.get("alt") or _alt()
        if old or d["engine"] not in ("low", "medium") or stopped_by_user(status(lite=True).get("last")) or ai_order.load()["now"].get(alt) == "off":
            CHOICE.unlink(missing_ok=True)
            return None
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError):
        CHOICE.unlink(missing_ok=True)
        return None
    _STATE.update(alt=alt, restored=True)
    _STATE["engine"] = d["engine"]
    print(f"解析AI: 起動し直す前に選んでいた {_alt_label()} で、残りの図面を続けます(読み終えたら優先順位どおりに戻ります)")
    return alt


def start(reason: str, pages: Optional[list[str]] = None, _tried: Optional[list[str]] = None) -> dict:
    """OpenCode を裏で起動する。すでに動いていれば何もしない。"""
    cfg = config()
    m = str(cfg.get("model") or "")
    if m.startswith("lmstudio/") and m not in lmstudio_models(cfg):
        if _STATE.get("preparing"):
            return {"started": False, "message": "LM Studio を準備中です(サーバー起動・モデル読み込み)"}
        _STATE["preparing"] = m

        def _prep():                              # 読み込みに数分かかることがあるので裏で準備してから起動する
            try:
                ok, msg = lmstudio_prepare(m, cfg)
                _write_run({"event": "lmstudio", "model": m, "ok": ok, "message": msg, "at": datetime.now().isoformat(timespec="seconds")})
                if ok:
                    _STATE["preparing"] = None
                    start(reason, pages, _tried)
            finally:
                _STATE["preparing"] = None
        threading.Thread(target=_prep, daemon=True).start()
        return {"started": True, "message": f"LM Studio を準備しています({m})。読み込みが終わると図面解析を始めます"}
    if not cfg.get("enabled"):
        return {"started": False, "message": "config/agent.yaml で enabled: false になっています"}
    if not _tried and not status().get("running"):     # 【3】から【2】へ戻されたフォルダは、整っていても解析し直す(2026-10-23)
        from . import store
        store.PREP.update(active=True, step="準備を始めています", done=0, total=0)   # 画面に「解析の準備中 ○/●件」(2026-11-19)
        try:
            pages = _prepare_pages(store, cfg, pages, reason)
        finally:
            store.PREP["active"] = False
        if not pages:
            return {"started": False, "message": "読み取り待ち(TODO)の図面はありません"}
    if status().get("running"):                       # アプリを起動し直した後でも、前の作業が続いていれば2つ目は起動しない
        return {"started": False, "message": "読み取りAIは作業中です(終わってから)", "running": True}
    # 2026-12-22 ユーザー指示: 人がボタンで選んでいなければ、優先順位の上から使える物(ai_order.py)。全部休み中なら OpenCode を試す
    engine = _STATE.get("engine")
    ru = ai_order.rest_until("opencode")
    if not engine and ru and not ai_usage.by_hand(reason) and not next_ai(cfg):       # 枠切れなどで休み中 → 戻る時刻まで頼まない(頼んでも断られて、記録に残るだけ。2026-12-24)
        msg = f"OpenCode が休み中なので、{datetime.fromtimestamp(ru):%H:%M} までは始めません(読み取り待ち {len(pages or [])} ページ)。すぐ読みたい時は、常駐モニターの「AIの優先順位と動作」で Claude などの「今すぐ解析」を押してください"
        if _AUTO["said"] != msg:
            _AUTO["said"] = msg
            print(f"解析AI: {msg}")
        return {"started": False, "message": msg}
    if not engine:
        k = _STATE.pop("once", None) or next_ai(cfg) or ("opencode" if ai_order.load(cfg)["now"]["opencode"] == "auto" else None)
        if not k and ai_order.held("opencode"):
            return {"started": False, "message": f"{ai_order.held('opencode')}。ほかに今すぐ自動で使えるAIが無いので、始めません(読み取り待ちはそのまま残ります)"}
        if not k:
            return {"started": False, "message": "自動で使う解析AIがありません(常駐モニターの「解析AI → AIの優先順位とアカウント」で「自動」のAIを決めるか、休み中のAIが戻るのを待ってください)"}
        _STATE["alt"] = None if k == "opencode" else k
        w = ai_window.now()
        engine = None if k == "opencode" else w["level"] if w and w["key"] == k else "low"
    # engine: None = OpenCode / "low" "medium" = Claude(Sonnet)で代わりに(人がターミナルで選んだ時だけ。2026-11-11)
    exe = find_claude(cfg) if engine else find_command(cfg)
    if not exe:
        if engine:
            _STATE["engine"] = None
            return {"started": False, "message": f"{_alt_label(cfg)} の CLI が見つかりません"}
        return {"started": False, "message": f"{cfg.get('command')} が見つかりません(OpenCode がインストールされ、PATH が通っているか確認)"}
    if engine:
        an, nm = _alt(cfg), _alt_label(cfg)
        lim = int((cfg.get(an) or {}).get("daily_runs") or 0)
        booked = (ai_window.now() or {}).get("key") == an          # 時間を決めた解析: 1日の回数に数えない・上限で止めない
        if lim and not booked and alt_used_today(an) >= lim:
            _STATE["engine"] = None
            _STATE["alt"] = None
            if an == "gemini":
                _gem_cost_say(f"解析AI料金: Gemini は今日の上限({lim}回)を使い切りました。")
            print(f"解析AI: {nm} は今日の上限({lim}回)に達したので、優先順位の次のAIで続けます")
            return start(reason, pages, _tried)
        if an == "gemini":
            _gem_cost_say("解析AI料金: Gemini を起動します。ここまで")
        if not booked:
            _alt_count(an)
        nth = "時間指定" if booked else f"今日 {alt_used_today(an)}回目"
    with _LOCK:
        if _STATE["proc"] and _STATE["proc"].poll() is None:
            return {"started": False, "message": "読み取りAIは作業中です(終わってから)", "running": True}
        now = datetime.now()
        stamp = now.strftime("%Y%m%d_%H%M%S")
        while (LOGS / f"agent_{stamp}.log").exists():      # 同じ秒に起動し直すと、前の作業のログが消えて原因が分からなくなる
            now += timedelta(seconds=1)
            stamp = now.strftime("%Y%m%d_%H%M%S")
        LOGS.mkdir(parents=True, exist_ok=True)
        def _line(pg):                             # 同じ案件の解析済みの要点は run.py page が出す(見本JSONを丸ごと読まなくてよい。2026-11-19)
            return f"- {pg}"
        try:                                       # 今回読むページの説明とコード早見表を、起動の前にファイルにしておく(コマンドが使えないAIでも探し回らない。2026-12-24)
            from . import ai_tools
            ai_tools.prepare_files(ids=list(pages or []))
        except Exception as ex:  # noqa: BLE001
            print(f"解析AI: 事前の説明ファイルを作れませんでした(解析は続けます): {ex}")
        page_list = "\n".join(_line(p) for p in (pages or [])) or "- (【2】見積もり中 の extraction.status が TODO のページすべて)"
        prompt = str(cfg.get("prompt") or "").replace("{pages}", page_list).replace("{reason}", reason)
        prompt_file = LOGS / f"agent_prompt_{stamp}.md"
        prompt_file.write_text(prompt, encoding="utf-8")
        rel_prompt = prompt_file.relative_to(BASE).as_posix()
        message = str(cfg.get("message") or "【6】DATA/見積もり依頼.md の手順だけを実行してください(フォルダ名は先頭の【6】も含めて「【6】DATA」です)。今回の対象は {prompt_file}").replace("{prompt_file}", rel_prompt)
        log = LOGS / f"agent_{stamp}.log"
        env = None
        if str(cfg.get("model") or "").startswith("lmstudio/"):   # LM Studio のモデル → OpenCode に場所を教える設定を作って渡す
            lc = _write_local_config(cfg, list(dict.fromkeys(lmstudio_models(cfg) + [cfg["model"]])))
            if lc:
                import os as _os
                env = {**_os.environ, "OPENCODE_CONFIG": str(lc)}
        if cfg.get("allow_all", True):             # 許可の確認で止まらないよう、全部「常に許可」で起動する(ユーザー指示 2026-10-23)
            import os as _os                       # 見積アプリから起動した時だけ。OpenCode 全体の設定は変えない
            perm = {"*": "allow", "read": "allow", "edit": "allow", "bash": "allow", "webfetch": "allow",
                    "external_directory": "allow", "doom_loop": "allow"}
            env = {**(env or _os.environ), "OPENCODE_PERMISSION": json.dumps(perm),
                   "OPENCODE_CONFIG_CONTENT": json.dumps({"permission": perm})}
        import os as _os                           # AIが動かす python の出力を UTF-8 に(ログ・進捗の文字化け対策。2026-10-30)
        env = {**ai_env(env), "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
               "QUOTE_AI_MODEL": ((f"gemini-{(cfg.get('gemini') or {}).get('model') or 'auto'}" if _alt(cfg) == "gemini" else _gpt_name(cfg) if _alt(cfg) == "chatgpt" else f"claude-{(cfg.get('claude') or {}).get('model') or 'sonnet'}({engine})") if engine
                                  else str(cfg.get("model") or "opencode"))}    # run.py put --done が extraction.by に入れる(2026-11-19)
        if engine and _alt(cfg) == "gemini" and not env.get("GEMINI_API_KEY"):
            k = _user_env("GEMINI_API_KEY")      # setx した後にアプリを起動し直していないと見えないので、ユーザー環境変数(レジストリ)から読む(2026-11-26)
            if k:
                env["GEMINI_API_KEY"] = k
            else:
                print("解析AI: GEMINI_API_KEY が設定されていません(setx GEMINI_API_KEY \"キー\" を実行してください)")
        bad = ai_usage.preflight(str(ai_dir(cfg)), env)      # AIに頼む前に、AIと同じ環境でコマンドが動くか(トークンは使わない。2026-12-24)
        if bad:
            print(f"[!] アプリの修正が必要: {bad}")
            _STATE["engine"] = _STATE["alt"] = None
            return {"started": False, "message": bad}
        args = [exe, *[str(a) for a in (cfg.get("args") or [])]]
        if cfg.get("model"):                       # 見積アプリから起動する時だけのモデル(OpenCode 全体の設定は変えない)
            args += ["--model", str(cfg["model"])]
            v = variant_of(cfg)
            effs = model_info(str(cfg["model"])).get("efforts")
            if v and (not effs or v in effs):          # 考える深さ(そのモデルに無い深さは付けない)
                args += ["--variant", v]
        args.append(message)
        if engine:                                 # Claude Code(Sonnet)で同じ依頼をする。許可は読む・書く・python だけ(2026-11-11)
            cc = cfg.get("claude") or {}
            if _alt(cfg) == "gemini":              # Gemini CLI: gemini [-m モデル] --yolo -p "<依頼>"(--yolo = ファイル操作・コマンドを確認なしで実行)
                gc = cfg.get("gemini") or {}
                args = [exe] + ([str(gc.get("model_flag") or "-m"), str(gc["model"])] if gc.get("model") else []) + [str(a) for a in (gc.get("args") or ["--yolo"])] + ["-p", message]
            elif _alt(cfg) == "chatgpt":           # Codex CLI: codex exec [設定] [--model モデル] "<依頼>"(2026-12-24 追加)
                gc = cfg.get("chatgpt") or {}
                args = [exe, "exec"] + [str(a) for a in (gc.get("args") or ["--sandbox", "workspace-write", "--skip-git-repo-check"])] + (["--model", str(gc["model"])] if gc.get("model") else []) + [message]
            else:
              args = [exe, "--model", str(cc.get("model") or "sonnet"), "--effort", engine, "--permission-mode", "acceptEdits",
                    "--allowedTools", str(cc.get("allowed_tools") or "Read,Write,Edit,Glob,Grep,Bash(python:*),Bash(py:*),Bash(python3:*),PowerShell(python:*),PowerShell(py:*)"),
                    "-p", message]
        if sys.platform == "win32" and cfg.get("utf8_console", True):
            # AIが使うシェル(PowerShell)の日本語が文字化けする対策(2026-11-11): 見えない窓の文字コードを UTF-8(65001)にしてから OpenCode を起動。
            # OpenCode が動かす PowerShell・python などはこの窓を引き継ぐので、日本語のパスや出力を UTF-8 で返す(AIも読める・ログも化けない)
            # Windows では文字列で渡す(cmd /s /c "…" は外側の " だけを外し、中は OpenCode の起動行のまま)。% " は依頼文から外す
            args = [a.replace('"', "'").replace("%", "％") for a in args]
            # cmd は \\NAS\… の場所では動けず C:\Windows に移ってしまうので、ドライブ文字(ai_workdir)ならそこへ、無ければ pushd で一時ドライブを割り当ててから起動する
            wd = str(ai_dir(cfg))
            args = 'cmd /d /s /c "' + ('pushd "' if wd.startswith("\\\\") else 'cd /d "') + wd + '" && chcp 65001 >nul && ' + subprocess.list2cmdline(args) + '"'

        flags = 0x08000000 if sys.platform == "win32" else 0          # CREATE_NO_WINDOW(ターミナルを増やさない)
        lf = log.open("wb")
        try:
            proc = subprocess.Popen(args, cwd=str(ai_dir(cfg)), stdout=lf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                    creationflags=flags, env=env, **({} if sys.platform == "win32" else {"start_new_session": True}))
        except OSError as ex:
            lf.close()
            return {"started": False, "message": f"起動できませんでした: {ex}"}
        run = {"started_at": now.isoformat(timespec="seconds"), "reason": reason, "pages": pages or [],
               "command": (" ".join(args[:-1]) + " <依頼>") if isinstance(args, list) else ("chcp 65001 & " + (_alt(cfg) if engine else "opencode") + " … <依頼>"),
               "model": ((f"Gemini {(cfg.get('gemini') or {}).get('model') or '(既定)'}({nth})" if _alt(cfg) == "gemini" else f"ChatGPT {(cfg.get('chatgpt') or {}).get('model') or '(既定)'}({nth})" if _alt(cfg) == "chatgpt" else f"Claude {(cfg.get('claude') or {}).get('model') or 'sonnet'}(考える深さ {engine}・{nth})") if engine else (cfg.get("model") or "(OpenCode の設定のまま)")), "engine": _alt(cfg) if engine else "opencode", "gem_model": ((cfg.get("gemini") or {}).get("model") or "(既定)") if engine and _alt(cfg) == "gemini" else None, "prompt_file": prompt_file.relative_to(DATA).as_posix(),
               "log": log.relative_to(DATA).as_posix(), "pid": proc.pid}
        _STATE.update(proc=proc, run=run, restored=False)
    _write_run({**run, "event": "start"})
    print(f"解析AI 作業開始: {len(pages or [])}ページ({reason}) モデル {run['model']}")

    limit = float(cfg.get("max_minutes") or 0) * 60
    t_start = time.time()
    local = str(cfg.get("model") or "").startswith("lmstudio/")
    fb = float(((cfg.get("lmstudio") or {}).get("fallback_after_sec") if local else None) or cfg.get("fallback_after_sec") or 0)
    tried = list(_tried or []) + [str(cfg.get("model") or "")]
    if engine:                                     # 代わりのAI(agy など)は終わるまで何も出さないことがあるので「最初の1行」の見張りはしない(2026-11-26)
        fb = 0

    def _check_quota() -> bool:                    # 無料枠を使い切った(OpenCode は黙って何時間も待ち続ける)→ すぐ止めて、いつ戻るかを残す(2026-10-29)
        try:
            with open(log, "rb") as fh:
                size = fh.seek(0, 2)
                fh.seek(max(0, size - 60000))
                own = _dec(fh.read())
        except OSError:
            own = ""
        hit = _quota_hit(own) or (None if engine else _quota_hit(_opencode_log_text(t_start)))
        if not hit or proc.poll() is not None:
            return False
        _kill_tree(proc.pid)
        with _LOCK:
            run.update(stopped="AIの無料枠を使い切ったので停止", no_response=True, quota_text=hit,
                       quota_seen_at=datetime.now().isoformat(timespec="seconds"), auto_stopped=False)
        print(f"解析AI: 無料枠を使い切ったので止めました: {hit}")
        if not engine:
            _rest_opencode(hit, (_quota_info({**run, "event": "end", "returncode": 1}, hit) or {}).get("reset_at"))
        return True                                # 続きを次のAIに渡すのは、後片付けが終わってから(_wait の最後)

    def _watch():                                  # 最初の1行から進まない(モデルが応答しない)時は次のモデルで起動し直す
        if not fb:
            return
        t0 = time.time()
        while proc.poll() is None and time.time() - t0 < fb:
            time.sleep(5)
            if _check_quota():
                return
            if _log_started(log):
                return
        if proc.poll() is not None or _log_started(log):
            return
        # 2026-10-29: モデルは人が選んだ物で固定(自動で別のモデルに切り替えない)。auto_switch_model: true の時だけ切り替える
        nxt = next((m for m in all_models(cfg) if m not in tried), None) if cfg.get("auto_switch_model") else None
        _kill_tree(proc.pid)
        with _LOCK:
            run["stopped"] = f"{int(fb)}秒たってもモデル {cfg.get('model')} が応答しないので停止" + (f" → {nxt} に切り替え" if nxt else "")
            run["no_response"] = True
            run["oc_log"] = _oc_evidence(t_start)
            print("解析AI: 止まった時の OpenCode のログ: " + (run["oc_log"] or "(エラーや上限の行は見つかりません)"))
        if nxt:
            proc.wait()
            time.sleep(2)
            set_model(nxt, by_user=False)
            start(f"{reason}(モデル切り替え)", pages, tried)
    threading.Thread(target=_watch, daemon=True).start()

    fin: dict = {}

    def _fin():                                    # 本当に終わった時刻。下の _wait は、取り込みなどで数分待たされる事がある(2026-12-24 所要時間とトークンが次の作業の分まで足された)
        proc.wait()
        fin["at"] = datetime.now().isoformat(timespec="seconds")
    threading.Thread(target=_fin, daemon=True).start()

    def _wait():
        stall_kill = 0 if engine else float(cfg.get("stall_kill_sec") or 0)   # ログが増えないまま長く止まっていたら止めて続きへ(2026-10-29)。代わりのAIは max_minutes だけで止める
        last_size, last_move, last_col = -1, time.time(), time.time()
        last_watch = time.time()
        clock = ai_usage.Clock(run)
        rc = None
        while rc is None:
            try:
                rc = proc.wait(timeout=10)
                break
            except subprocess.TimeoutExpired:
                pass
            now_t = time.time()
            if _check_quota():                    # 無料枠切れ → 止めた(次の回で proc.wait が終わる)
                continue
            try:
                sz = log.stat().st_size
            except OSError:
                sz = last_size
            if sz != last_size:
                last_size, last_move = sz, now_t
            if COLLECT and now_t - last_col >= 20:       # 書き終えた結果をすぐ検査して返す(NG を AI が作業中に直せる)
                last_col = now_t
                try:
                    COLLECT()
                except Exception:  # noqa: BLE001  終わった後と、2分ごとの見回りでもう一度取り込む
                    pass
            why = None
            if now_t - last_watch >= 30:                 # 無駄づかいの見張り(30秒ごと。AIには聞かない)
                last_watch = now_t
                waste = ai_usage.runaway(run, str(ai_dir(cfg)))
                if waste and proc.poll() is None:
                    print(f"[!] 解析AIを止めました(トークンを守るため): {waste}")
                    _kill_tree(proc.pid)
                    rc = proc.wait()
                    with _LOCK:
                        run["stopped"], run["wasted"] = waste, True
                    break
                try:                                     # 1枚の時間(モデルごとの実績から決めた時間で知らせる・止める)
                    say, slow = clock.tick(now_t - last_move, now_t)
                except Exception:  # noqa: BLE001  計れない時は、これまでの見張り(無反応・全体の時間)だけで続ける
                    say = slow = None
                if say:
                    print(f"[!] 解析AI: {say}")
                if slow and proc.poll() is None:
                    print(f"[!] 解析AIを止めました: {slow}")
                    _kill_tree(proc.pid)
                    rc = proc.wait()
                    with _LOCK:
                        run.update(stopped=slow, slow=True, auto_stopped=True)
                    break
            if limit and now_t - t_start > limit:          # 決めた時間を過ぎたら止める(止め忘れ・止まらない時の保険)
                why = f"{int(limit // 60)}分を超えたので自動で停止"
            elif stall_kill and now_t - last_move > stall_kill:
                why = f"{int(stall_kill // 60)}分ログが増えないので自動で停止(モデルが応答しない)"
                run["stall_killed"] = True
                run["oc_log"] = _oc_evidence(t_start)
                print("解析AI: 止まった時の OpenCode のログ: " + (run["oc_log"] or "(エラーや上限の行は見つかりません。OpenCode のログに何も出ていません)"))
            if why:
                _kill_tree(proc.pid)
                rc = proc.wait()
                with _LOCK:
                    run["stopped"] = why
                    run["auto_stopped"] = True
        lf.close()
        with _LOCK:
            run.update(ended_at=fin.get("at") or datetime.now().isoformat(timespec="seconds"), returncode=rc)      # 次の作業がもう始まっていても、自分の終わりは必ず残す
        if rc not in (0, None) and not run.get("quota_text"):      # すぐ断られて終わった時も、枠切れなら枠切れとして扱う(「エラーで終わった」にしない)
            q = _log_quota(run.get("log"))
            if q:
                run["quota_text"] = q
                if not engine:
                    _rest_opencode(q, (_quota_info({**run, "event": "end", "returncode": rc}, q) or {}).get("reset_at"))
        _STATE["after"] = t_end = time.time()
        _write_run({**run, "event": "end"})
        mins = int((datetime.fromisoformat(run["ended_at"]).timestamp() - t_start) / 60)
        why = run.get("stopped") or ("完了" if rc == 0 else "AIの無料枠・使用量の上限に当たった" if run.get("quota_text") else f"終了コード {rc}")
        print(f"解析AI 作業停止: {why}  約{mins}分")
        if rc not in (0, None) and "--variant" in args and time.time() - t_start < 30:
            try:                                   # この OpenCode が --variant を知らない → 深さの指定なしで1回だけ起動し直す
                txt = log.read_text(encoding="utf-8", errors="replace").lower()
            except OSError:
                txt = ""
            if not _quota_hit(txt) and re.search(r"(unknown|invalid|unsupported|unrecognized|not found|not support)[^\n]{0,80}variant|variant[^\n]{0,80}(unknown|invalid|unsupported|unrecognized|not found|not support)", txt):
                _NO_VARIANT.add(str(cfg.get("model") or ""))
                print("解析AI: このモデルは考える深さの指定を受け付けないので、指定なしで起動し直します")
                ai_usage.record(run, [], str(ai_dir(cfg)))
                start(f"{reason}(深さの指定なしで再起動)", pages, _tried)
                return
        try:                                       # AIが事実を埋めたら価格を計算し直す(AIが price を忘れても一覧に出るように)
            from . import store
            if COLLECT:                              # AIが書き終えた事実ファイルを、残りを数える前に取り込む(2分ごとの見回りを待つと「1ページも読めずに終わった」と間違える。2026-12-24)
                try:
                    COLLECT()
                except Exception as ex:  # noqa: BLE001
                    print(f"解析AIの結果を取り込めませんでした(2分ごとの見回りでもう一度試します): {ex}")
            store.recalc_all()
            store.note_ai_finished([store._page_path(pg) for pg in pages or []])   # 解析が終わった時刻を、読み取りの更新日として残す
            moved = store.sweep()["moved"]           # 解析が終わったページは アプリが【2】→【3】へ移す(AIには移させない。書いた直後の60秒は次の見回りで)
            if moved:
                print(f"解析済みのフォルダを【3】へ移しました: {', '.join(moved)}")
            left = store.todo_pages()                # 終わった後に TODO が残っていれば、優先 → 古い順で続ける(今の解析は止めない)
            done_now = [pg for pg in pages or [] if pg not in left]
            try:                                     # この作業で解析し終えたページを残す(常駐モニターの「作業の履歴」)
                with DONE_LOG.open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"started_at": run.get("started_at"), "ended_at": run.get("ended_at"), "done": done_now,
                                        "left": len(left)}, ensure_ascii=False) + "\n")
            except OSError:
                pass
            clock.done(done_now, max(clock.t, datetime.fromisoformat(run["ended_at"]).timestamp()))
            ai_usage.record({**run, "page_times": clock.times, "lag_min": round(clock.lag / 60, 1), "quota_text": run.get("quota_text") or _log_quota(run.get("log"))}, done_now, str(ai_dir(cfg)))
            if run.get("wasted"):                    # 同じ止まり方をくり返さないように、このAIは休ませる
                ai_order.rest(run.get("engine") or "opencode", _back_at(run.get("engine")), run["stopped"])
            hold = ai_usage.held()
            left = [pg for pg in left if pg not in hold]
            gem_q = None
            if run.get("engine") == "gemini":
                _gem_cost_add(run, len(done_now))
            eng_nm = {"gemini": "Gemini", "claude": "Claude", "chatgpt": "ChatGPT"}.get(run.get("engine"))
            if eng_nm:                              # 終わった時のログに枠切れ・上限の文言があれば、読めたページがあってもすぐ OpenCode へ(2026-11-26。Claude も 2026-12-09)
                gem_q = _log_quota(run.get("log")) or run.get("quota_text")
            if eng_nm and (gem_q or (not done_now and pages)) \
                    and not str(run.get("stopped") or "").startswith(("ボタン", "時間指定")):
                if run.get("engine") == "gemini":
                    _gem_rest(gem_q)
                else:
                    ai_order.rest(run["engine"], _back_at(run["engine"], gem_q), gem_q or "1ページも読めずに終わった")
                _STATE["engine"] = None                                   # ボタンで選んだ分はここまで。続きは優先順位の次のAI
                _STATE["alt"] = None
                print(f"解析AI: {eng_nm} が{'上限・枠切れ・残高切れ' if gem_q else '1ページも読めずに終わった'}ので、優先順位の次のAIで続けます" + (f"({gem_q})" if gem_q else ""))
                if left and cfg.get("auto_continue", True) and (not done_now or run.get("stopped")):   # 読めたページがあり止めていない時は、下の「続き」が OpenCode で始める
                    _later(5, lambda: start(f"{eng_nm} の続き(残り{len(left)}ページ)", left))
            if done_now:
                _STATE["stall_retry"] = 0
                _STATE.pop("slow_retry", None)
            if left and done_now and (not run.get("stopped") or run.get("auto_stopped")) and cfg.get("auto_continue", True):   # 時間切れ・無反応で止めた時も、読めたページがあれば続ける
                _later(5, lambda: start(f"続き(残り{len(left)}ページ)", left))
            elif left and run.get("slow") and cfg.get("auto_continue", True):   # 時間がかかり過ぎて止めた: 混雑ならもう一度で済むことが多いので1回だけ出し直す。2回目は休ませて、次のAIへ
                if not _STATE.pop("slow_retry", None):
                    _STATE["slow_retry"] = True
                    print("解析AI: 1分後に、もう一度だけ頼みます")
                    _later(60, lambda: start("時間がかかり過ぎたため出し直し", left))
                else:
                    ai_order.rest(run.get("engine") or "opencode", _back_at(run.get("engine")), run["stopped"])
                    _STATE["engine"] = _STATE["alt"] = None
                    ask_claude("2回続けて時間がかかり過ぎました")
            elif left and run.get("stall_killed") and cfg.get("auto_continue", True):   # 5分無反応で止めた → 1ページも進んでいなくても出し直す(ユーザー指示 2026-10-29)
                n_retry = int(_STATE.get("stall_retry") or 0) + 1
                _STATE["stall_retry"] = n_retry
                mx = int(cfg.get("stall_retry_max") or 3)
                if n_retry <= mx:
                    print(f"解析AI: 無反応で止めたので解析依頼を出し直します({n_retry}/{mx}回目)")
                    _later(5, lambda: start(f"無反応のため出し直し{n_retry}回目(残り{len(left)}ページ)", left))
                else:
                    _STATE["stall_retry"] = 0
                    print(f"解析AI: 出し直しても{mx}回続けて進まないので止めます(モデルを変えるか、止まっているページを確認してください)")
                    if not _STATE.get("engine"):
                        _rest_opencode(f"無反応で{mx}回出し直しても進まない")
                        ask_claude(f"無反応で{mx}回出し直しても進みません")
            elif left and not done_now and rc not in (0, None) and not _STATE.get("engine") and not str(run.get("stopped") or "").startswith("ボタン") and not run.get("quota_text") and run.get("engine") == "opencode":
                w = "無駄づかいの疑いで止めました" if run.get("wasted") else f"OpenCode がエラーで終わりました(終了コード {rc})"
                _rest_opencode(w)
                ask_claude(w)
            elif left and run.get("quota_text") and run.get("engine") == "opencode":   # トークン切れ → 優先順位の次のAIが続きを読む(2026-12-22 ユーザー指示)
                ask_claude("トークン切れです")
            if not left and _STATE.get("engine"):        # 全部読み終えたら、次からはまた OpenCode
                print(f"解析AI: {_alt_label()}での処理が終わりました。次からは優先順位どおりに戻ります")
                _STATE["engine"] = None
                _STATE["alt"] = None
        except FileNotFoundError:
            pass                                   # 【2】→【3】へ移った直後だけ。次の見回りで計算する(2026-12-11 赤字を出さない)
        except Exception as ex:  # noqa: BLE001
            print(f"再計算できませんでした: {ex}")
        if _STATE.get("after") == t_end:           # 続きを予約しなかった
            _STATE["after"] = 0
    threading.Thread(target=_wait, daemon=True).start()
    return {"started": True, "message": f"読み取りAI({ai_order.LABEL.get(run['engine'], 'OpenCode')})を起動しました", "run": run}


def history(days: int = 7) -> dict:
    """解析AIの作業の履歴(新しい順): 開始・終了・分・モデル・理由・対象ページ・解析できたページ・結果・ログ。日ごとの合計も。
    解析できたページは agent_done.jsonl(2026-11-25 から)。それより前の作業は「次の作業の対象に残っていない = 終わった」で推定する"""
    since = (datetime.now() - timedelta(days=max(1, days))).strftime("%Y-%m-%d")
    starts, ends = {}, {}
    try:
        for l in RUNS.read_text(encoding="utf-8").splitlines()[-4000:]:
            try:
                r = json.loads(l)
            except ValueError:
                continue
            k = r.get("started_at") or ""
            if k[:10] < since:
                continue
            (ends if r.get("event") == "end" else starts)[k] = r
    except OSError:
        pass
    done = {}
    try:
        for l in DONE_LOG.read_text(encoding="utf-8").splitlines()[-4000:]:
            try:
                r = json.loads(l)
            except ValueError:
                continue
            done[r.get("started_at") or ""] = r
    except OSError:
        pass
    use_all = ai_usage.rows(max(1, days))
    use = {r["started_at"]: r for r in use_all if r.get("kind") == "run"}
    keys = sorted(set(starts) | set(ends))
    running = bool(status(lite=True).get("running"))
    rows = []
    for i, k in enumerate(keys):
        st, en = starts.get(k) or {}, ends.get(k) or {}
        r = {**st, **en}
        pages = list(r.get("pages") or [])
        if k in done:
            got, guess = list(done[k].get("done") or []), False
        elif en and i + 1 < len(keys):
            nxt = set((starts.get(keys[i + 1]) or ends.get(keys[i + 1]) or {}).get("pages") or [])
            got, guess = [p for p in pages if p not in nxt], True
        else:
            got, guess = [], True
        try:
            mins = round((datetime.fromisoformat(r["ended_at"]) - datetime.fromisoformat(k)).total_seconds() / 60, 1) if r.get("ended_at") else None
        except (ValueError, KeyError):
            mins = None
        now_run = not en and i == len(keys) - 1 and running
        res = "作業中" if now_run else (r.get("stopped") or ("完了" if r.get("returncode") == 0 else
                                                             (f"終了コード {r.get('returncode')}" if en else "記録なし(アプリの再起動など)")))
        rows.append({"started_at": k, "ended_at": r.get("ended_at"), "minutes": mins, "model": r.get("model"), "code": ai_names.code(r.get("model")), "reason": r.get("reason"),
                     "pages": pages, "done": got, "guess": guess, "result": res, "running": now_run, "log": r.get("log"),
                     "engine": r.get("engine"), "usage": {x: use[k].get(x) for x in ("tokens", "per_page", "ops", "warn")} if k in use else None})
    rows.reverse()
    per_day: dict = {}
    for r in rows:
        d = per_day.setdefault(r["started_at"][:10], {"day": r["started_at"][:10], "runs": 0, "pages": 0, "ok": 0, "stalled": 0, "minutes": 0.0})
        d["runs"] += 1
        d["pages"] += len(r["done"])
        d["ok"] += 1 if r["result"] == "完了" else 0
        d["stalled"] += 1 if ("応答しない" in r["result"] or "応答しない" in str(r["result"])) else 0
        d["minutes"] = round(d["minutes"] + (r["minutes"] or 0), 1)
    for day, u in ai_usage.days(use_all).items():
        per_day.setdefault(day, {"day": day, "runs": 0, "pages": 0, "ok": 0, "stalled": 0, "minutes": 0.0})["use"] = u
    return {"rows": rows, "speed": ai_usage.speed(), "held": sorted(ai_usage.held()), "days": sorted(per_day.values(), key=lambda x: x["day"], reverse=True)}


def run_log(rel: str) -> str:
    """作業1回分のログ(logs/agent_*.log だけ。最後の20000文字)"""
    name = Path(str(rel or "")).name
    if not re.fullmatch(r"agent_\d{8}_\d{6}\.log", name):
        return ""
    try:
        return _ANSI.sub("", (LOGS / name).read_text(encoding="utf-8", errors="replace"))[-20000:]
    except OSError:
        return ""


_TOKEN = {"ok": None, "at": None, "message": ""}


_TOKEN_FILE = LOGS / "ai_token.json"


def check_token_on_start() -> dict:
    """起動時の確認。前の確認から probe_min(60分)たっていなければ、AIに聞かずに前の結果を使う(2026-12-24)。
    更新や再起動のたびに聞いて、無料枠を減らしていたため"""
    try:
        d = json.loads(_TOKEN_FILE.read_text(encoding="utf-8"))
        age = time.time() - float(d["ts"])
        if 0 <= age < _probe_sec() and d.get("model") == str(config().get("model") or ""):
            _TOKEN.update(ok=d["ok"], at=d["at"], message=d["message"])
            _PROBE.update(at=float(d["ts"]))
            print(f"解析AI トークン確認: 前の結果を使います({d['at'][11:16]} {'トークンあり' if d['ok'] else 'トークンなし'}。{int(_probe_sec() // 60)}分以内は聞き直しません)")
            return {"ok": d["ok"], "message": d["message"]}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return check_token()


def check_token(timeout: int = 120) -> dict:
    """起動時の確認(2026-11-04): OpenCode に「モデル名だけ答えて」と1回だけ聞き、返事が来ればトークンあり。
    無料枠切れ・応答なしならトークンなし。結果はアプリのターミナルに出す"""
    import os as _os
    if ai_order.held("opencode"):                  # 使わない間は、1行の確認もしない
        return {"ok": False, "message": ai_order.held("opencode")}
    cfg = config()
    exe = find_command(cfg)
    model = str(cfg.get("model") or "")
    if not exe:
        r = {"ok": False, "message": "OpenCode が見つかりません"}
    elif model.startswith("lmstudio/"):
        r = {"ok": True, "message": f"ローカルモデル({model})なのでトークンの確認はしません"}
    else:
        args = [exe, *[str(a) for a in (cfg.get("args") or ["run"])]] + (["--model", model] if model else []) + ["あなたのモデル名だけを1行で答えてください"]
        env = {**_os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        t0 = datetime.now()
        try:
            cp = subprocess.run(args, cwd=str(ai_dir(cfg)), capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL, env=env,
                                creationflags=0x08000000 if sys.platform == "win32" else 0)
            out = _ANSI.sub("", _dec(cp.stdout or b"") + "\n" + _dec(cp.stderr or b""))
        except subprocess.TimeoutExpired as ex:
            out = _ANSI.sub("", _dec(ex.stdout or b"") + "\n" + _dec(ex.stderr or b"")) + f"\n(応答なし {timeout}秒)"
            cp = None
        hit = _quota_hit(out) or _quota_hit(_opencode_log_text(t0.isoformat(timespec="seconds")))
        ans = [x.strip() for x in out.splitlines() if x.strip() and not x.strip().startswith(">") and "応答なし" not in x]
        if hit:
            r = {"ok": False, "message": "トークンなし(無料枠切れ)。直す物はありません。枠が戻るまで待ちます"}
            _rest_opencode(hit)
        elif cp is not None and cp.returncode == 0 and ans:
            r = {"ok": True, "message": f"トークンあり(モデル {model or '既定'} の返事: {ans[-1][:60]})"}
        else:
            r = {"ok": False, "message": f"返事がありません({model or '既定'}): " + ((ans[-1][:100]) if ans else "応答なし")}
    if exe and not model.startswith("lmstudio/"):
        ai_usage.note("check", "opencode", str(ai_dir(cfg)), t0.timestamp(), model, "トークン確認")
    _TOKEN.update(ok=r["ok"], at=datetime.now().isoformat(timespec="seconds"), message=r["message"])
    try:
        _TOKEN_FILE.write_text(json.dumps({**_TOKEN, "ts": time.time(), "model": model}, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    if r["ok"]:
        ai_order.wake("opencode")                  # 返事が来たので、順番に戻す
    if r["ok"]:                                    # 返事が来た = 前回の「応答なし」で自動再開を止めておく理由は無い(起動時の確認でもすぐ再開。2026-11-19)
        _PROBE.update(ok=True, at=time.time())
    print(f"解析AI トークン確認: {r['message']}")
    return r


_AUTO = {"last_try": 0.0, "said": ""}
_PROBE = {"at": 0.0, "ok": False, "busy": False}


def _probe_sec() -> float:
    """止まっている間に返事を確かめる間隔(秒)。config の probe_min(既定15分。2026-11-25 ユーザー指示: 回復したらすぐ続ける)"""
    try:
        return max(5.0, float(config().get("probe_min") or 15)) * 60
    except (TypeError, ValueError):
        return 900.0


def _back_at(key: Optional[str], quota: Optional[str] = None) -> float:
    """休ませたAIを、いつ順番に戻すか: 上限の文言に戻る時刻があればその時刻。無ければ probe_min 後(予約の時間の中は15分後)"""
    t = ai_window.reset_at(quota or "")
    if t:
        print(f"解析AI: {ai_order.LABEL.get(key or 'opencode', '')} の上限が戻るのは {datetime.fromtimestamp(t):%m/%d %H:%M} ごろです")
        return t
    w = ai_window.now()
    return time.time() + (min(900.0, _probe_sec()) if w and w["key"] == key else _probe_sec())


def _probe_ok() -> bool:
    """止まっている間、probe_min(既定15分)に1回だけ裏で check_token(OpenCode に1行だけ聞く)。返事が来ていれば True(使うと False に戻す)。
    「本日の解析枚数制限」と書いて何時間も止まったままになるのを防ぐ(2026-11-19)"""
    now = time.time()
    if now - _PROBE["at"] >= _probe_sec() and not _PROBE["busy"]:
        _PROBE.update(at=now, busy=True)

        def _run():
            try:
                _PROBE["ok"] = bool(check_token().get("ok"))
            except Exception:  # noqa: BLE001
                _PROBE["ok"] = False
            finally:
                _PROBE["busy"] = False
        threading.Thread(target=_run, daemon=True).start()
    return bool(_PROBE["ok"])


def adopt() -> Optional[dict]:
    """アプリの再起動をまたいで続いている解析AIを見守る(2026-11-20 ユーザー指示: 再起動では OpenCode を止めない)。
    止まったまま(ログが増えない)・決めた時間を超えた時だけ止める。終わったら終わりの記録を残す。2つ目は起動しない(status が running になる)"""
    if not RUNS.exists():
        return None
    try:
        lines = [l for l in RUNS.read_text(encoding="utf-8").splitlines() if l.strip()]
        last = json.loads(lines[-1]) if lines else None
    except (OSError, ValueError):
        return None
    if not last or last.get("event") != "start" or not _pid_alive(last.get("pid")):
        return None
    cfg = config()
    pid, log = int(last["pid"]), DATA / str(last.get("log") or "")
    stall_kill = float(cfg.get("stall_kill_sec") or 0) if last.get("engine") in (None, "opencode") else 0
    limit = float(cfg.get("max_minutes") or 0) * 60
    print(f"解析AI: アプリを起動し直す前から動いている作業を見守ります(PID {pid}・{last.get('started_at')} 開始)。2つ目は起動しません")

    def _loop():
        last_size, last_move = -1, time.time()
        try:
            t_start = datetime.fromisoformat(str(last.get("started_at"))).timestamp()
        except ValueError:
            t_start = time.time()
        why = None
        while _pid_alive(pid):
            time.sleep(10)
            try:
                sz = log.stat().st_size
            except OSError:
                sz = last_size
            now_t = time.time()
            if sz != last_size:
                last_size, last_move = sz, now_t
            if limit and now_t - t_start > limit:
                why = f"{int(limit // 60)}分を超えたので自動で停止"
            elif stall_kill and now_t - last_move > stall_kill:
                why = f"{int(stall_kill // 60)}分ログが増えないので自動で停止(モデルが応答しない)"
            if why:
                _kill_tree(pid)
                break
        end = {**last, "event": "end", "ended_at": datetime.now().isoformat(timespec="seconds"), "returncode": 1 if why else None,
               "adopted": True, "note": "アプリの再起動をまたいで動いた作業"}
        if why:
            end.update(stopped=why, auto_stopped=True, stall_killed="ログが増えない" in why)
        now = status(lite=True).get("last") or {}
        byhand = now.get("started_at") == last.get("started_at") and stopped_by_user(now)      # 「止める」で止めた時は、終わりの記録がもう入っている(上書きすると、人が止めた事が消える)
        if byhand:
            end = {**end, **now}
        else:
            _STATE["after"] = time.time()
            _write_run(end)
        todo = _todo_now()
        left, quota = set(todo), _log_quota(end.get("log"))
        done_now = [pg for pg in end.get("pages") or [] if pg not in left]
        ai_usage.record({**end, "quota_text": quota}, done_now, str(ai_dir(cfg)))
        print(f"解析AI: 再起動をまたいだ作業が{'止まりました: ' + why if why else '終わりました'}")
        if last.get("engine") == "gemini":
            _gem_cost_add(last, None)
        if last.get("engine") == "gemini":           # 再起動をまたいだ Gemini の作業でも、無料枠切れなら休ませる(2026-11-26)
            q = _log_quota(last.get("log"))
            if q:
                sec = _gem_rest(q)
                print(f"解析AI: Gemini が無料枠切れなので、{datetime.fromtimestamp(time.time() + sec).strftime('%m/%d %H:%M')} まで休ませて、優先順位の次のAIで続けます({q})")
        if not byhand and _STATE.get("engine") and last.get("engine") == _alt(cfg):      # 人が選んだAIの続き(起動し直す前と同じ扱い。2026-12-24)
            hold = ai_usage.held()
            rest = [pg for pg in todo if pg not in hold]
            if quota or (end.get("pages") and not done_now):
                if last["engine"] != "gemini":
                    ai_order.rest(last["engine"], _back_at(last["engine"], quota), quota or "1ページも読めずに終わった")
                _STATE["engine"] = _STATE["alt"] = None
                print("解析AI: 選んだAIが上限・枠切れか、1ページも読めずに終わったので、優先順位の次のAIで続けます")
            elif not rest:
                _STATE["engine"] = _STATE["alt"] = None
            else:
                return _later(5, lambda: start(f"続き(残り{len(rest)}ページ)", rest))
        _STATE["after"] = 0
    threading.Thread(target=_loop, daemon=True).start()
    return last


def _todo_now() -> list:
    from . import store
    try:
        if COLLECT:
            COLLECT()
        return store.todo_pages()
    except Exception:  # noqa: BLE001
        return []


def usage_start() -> None:
    """起動時に1回: 記録を始める前の作業も入れる(裏で)"""
    done = {}
    try:
        for ln in DONE_LOG.read_text(encoding="utf-8").splitlines():
            r = json.loads(ln)
            done[r.get("started_at")] = r.get("done")
    except (OSError, ValueError):
        pass
    ai_usage.backfill(RUNS, str(ai_dir()), done)


def stopped_by_user(last: Optional[dict]) -> bool:
    """人が「止める」で止めたままか。再開するまで、アプリからは始めない"""
    return str((last or {}).get("stopped") or "").startswith("ボタン")


def auto_resume() -> Optional[dict]:
    """【2】に読み取り待ち(TODO)が残っていて解析AIが止まっていれば、ボタンを押さなくても続きを始める(2026-11-04 ユーザー指示)。
    人が「停止」ボタンで止めた時・無料枠切れ(リセット前)・止まって5分たっていない時は始めない"""
    import time as _t
    from . import store
    cfg = config()
    if not cfg.get("enabled") or not cfg.get("auto_resume", True):
        return None
    st = status(lite=True)
    if st.get("running") or _STATE.get("preparing") or between():          # 片付け中・続きを始めるところなら任せる
        return None
    hold = ai_usage.held()
    todo = [pg for pg in store.todo_pages() if pg not in hold]      # 何度頼んでも結果が出ない図面は、人が押すまで頼まない
    if not todo:
        if _STATE.get("restored"):                # 起動し直した後に、残りがもう無い
            _STATE.update(engine=None, alt=None, restored=False)
        return None
    last = st.get("last") or {}
    chosen = bool(_STATE.get("engine") and _STATE.get("restored"))      # 起動し直す前に人が選んだAIの続き: 待たずに始める

    def say(msg):
        if _AUTO["said"] != msg:
            _AUTO["said"] = msg
            print(f"解析AI: {msg}")
    if not chosen and ai_order.held("opencode") and not next_ai(cfg):
        say(f"{ai_order.held('opencode')}。ほかに今すぐ自動で使えるAIが無いので、待ちます(読み取り待ち {len(todo)} ページ)")
        return None
    q = None if chosen else st.get("quota")
    if q:                                         # 止まっているAIの代わりに、優先順位の次のAIが使えるなら始める(2026-12-22)
        if last.get("engine") in (None, "opencode") and not ai_order.rest_until("opencode"):
            ra0 = q.get("reset_at")
            if ra0 and ra0 > datetime.now().isoformat(timespec="minutes"):
                _rest_opencode(q.get("message") or "", ra0)
        k = next_ai(cfg)
        if k and (k != "opencode" or last.get("engine") not in (None, "opencode")):
            q = None
    if q:
        ra = q.get("reset_at")
        if not ra or datetime.fromisoformat(ra) > datetime.now():
            if not ra and _probe_ok():          # リセット時刻が分からない「止まっている」は、probe_min(15分)に1回 実際に聞いてみて、返事が来たら続ける(2026-11-19)
                _PROBE["ok"] = False
                say("OpenCode が返事をしたので、解析を再開します")
            else:
                limit = q.get("kind") == "limit"
                say(f"{'トークン切れのため' if limit else '応答が無いので'}自動では始めません(TODO {len(todo)}ページ。{int(_probe_sec() // 60)}分ごとに返事を確かめて、返事が来たら再開します)。{q.get('message')}"
                    if not ra else f"トークン切れのため自動では始めません(TODO {len(todo)}ページ)。{q.get('message')}")
                ask_claude("トークン切れで止まっています" if limit else "無反応で止まっています", quiet=True)
                return None
    if stopped_by_user(last):
        say(f"停止ボタンで止めたので自動では始めません(TODO {len(todo)}ページ。続ける時は、見積画面の上の「解析を再開」)")
        return None
    ended = last.get("ended_at")
    try:
        if ended and (datetime.now() - datetime.fromisoformat(ended)).total_seconds() < 300 and not chosen:
            return None
    except ValueError:
        pass
    if _t.time() - _AUTO["last_try"] < 300:
        return None
    _AUTO["last_try"] = _t.time()
    _AUTO["said"] = ""
    return start(f"自動(TODOが残っている {len(todo)}ページ)", None)


# ---- OpenCode が動かない時に Claude(Sonnet)で代わりに処理する(2026-11-11 ユーザー指示)--------------------------------
#   勝手には切り替えない。アプリのターミナルに「Claudeに処理させますか?」と出し、人が 1(Sonnet 低)/ 2(Sonnet 中)/ N を入れた時だけ。
_ASK = {"pending": False, "reason": "", "at": 0.0}


def _alt(cfg: Optional[dict] = None) -> str:
    """今使う(または次にトレイから使う)代わりのAI: "claude" / "gemini"。
    2026-12-09: Claude と Gemini の両方をトレイから個別に起動できるように。トレイで選んだ方(_STATE["alt"])が優先。無ければ agent.yaml の fallback_engine"""
    a = _STATE.get("alt")
    if a in ("claude", "gemini", "chatgpt"):
        return a
    f = str((cfg or config()).get("fallback_engine") or "claude").lower()
    return f if f in ("gemini", "chatgpt") else "claude"


def _gpt_name(cfg: dict) -> str:
    return "chatgpt-" + str((cfg.get("chatgpt") or {}).get("model") or "codex")


def _logged_in(key: str) -> bool:
    """ログインの記録・キーが無いと分かっている時だけ False(分からない時は使ってみる)"""
    if key == "claude":
        return bool((Path.home() / ".claude" / ".credentials.json").exists() or os.environ.get("ANTHROPIC_API_KEY") or _user_env("ANTHROPIC_API_KEY"))
    if key == "chatgpt":
        return (Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "auth.json").exists()
    return True


def _ready(key: str, cfg: dict, limit: bool = True) -> bool:
    """そのAIを今 使えるか(コマンドがある・ログイン済み・1日の上限の前)"""
    if key == "opencode":
        return bool(find_command(cfg))
    lim = int((cfg.get(key) or {}).get("daily_runs") or 0) if limit else 0
    if key == "gemini" and time.time() < _gem_off_until():
        return False
    if key == "gemini":                            # 有料: 今月の目安を超えたら、自動では使わない(ボタンでは使える)
        s = gem_cost_summary()
        if s.get("budget_usd") and s["month_usd"] >= s["budget_usd"]:
            return False
    return bool(find_claude(cfg, key)) and _logged_in(key) and (not lim or alt_used_today(key) < lim)


def next_ai(cfg: Optional[dict] = None) -> Optional[str]:
    """次に自動で使うAI(優先順位と動作から。2026-12-22 ユーザー指示)。使える物が無ければ None"""
    cfg = cfg or config()
    w = ai_window.now()                            # 時間を決めた解析の間は、選んだAIが先(「ボタンを押した時だけ」・1日の上限があっても)
    if w and ai_order.load(cfg)["now"][w["key"]] != "off" and not ai_order.rest_until(w["key"]) and _ready(w["key"], cfg, False):
        return w["key"]
    return ai_order.pick(lambda k: _ready(k, cfg), cfg)


def _rest_opencode(why: str, reset_at: Optional[str] = None) -> None:
    """OpenCode が止まった → リセットの時刻(分からなければ probe_min)まで順番から外す"""
    until = time.time() + _probe_sec()
    try:
        if reset_at:
            until = max(datetime.fromisoformat(reset_at).timestamp(), time.time() + 60)
    except ValueError:
        pass
    ai_order.rest("opencode", until, why)


_GEM_OFF = LOGS / "gemini_off.json"            # Gemini を休ませる期限(無料枠のリセットまで。アプリを起動し直しても残す)


def _gem_off_until() -> float:
    try:
        f = float(json.loads(_GEM_OFF.read_text(encoding="utf-8")).get("until_ts") or 0)
    except (OSError, ValueError):
        f = 0.0
    return max(f, float(_STATE.get("gem_off_until") or 0))


def _gem_rest(text: Optional[str]) -> float:
    """Gemini が止まった → 休ませる。agy の「Resets in 166h15m9s」があればその時刻まで、無ければ probe_min。休む秒数を返す"""
    m = re.search(r"Resets in\s*(?:(\d+)h)?\s*(?:(\d+)m)?\s*(?:(\d+)s)?", text or "")
    sec = (int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60 + int(m.group(3) or 0)) if m else 0
    sec = max(sec, _probe_sec())
    until = time.time() + sec
    _STATE["gem_off_until"] = until
    try:
        _GEM_OFF.write_text(json.dumps({"until_ts": until, "until": datetime.fromtimestamp(until).isoformat(timespec="minutes"),
                                        "why": (text or "")[:300]}, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return sec


def _log_quota(rel: Optional[str]) -> Optional[str]:
    try:
        with open(DATA / str(rel or ""), "rb") as fh:
            fh.seek(max(0, fh.seek(0, 2) - 60000))
            return _quota_hit(_dec(fh.read()))
    except OSError:
        return None


def _alt_label(cfg: Optional[dict] = None) -> str:
    return {"gemini": "Gemini", "chatgpt": "ChatGPT"}.get(_alt(cfg), "Claude(Sonnet)")


_GEM_USE = LOGS / "gemini_usage.json"           # 1日に何回 Gemini を起動したか {"日付": 回数}


_ALT_USE = {"gemini": _GEM_USE, "claude": LOGS / "claude_usage.json", "chatgpt": LOGS / "chatgpt_usage.json"}   # 1日に何回起動したか(Claude も。2026-12-09)


def alt_used_today(name: str) -> int:
    try:
        return int(json.loads(_ALT_USE[name].read_text(encoding="utf-8")).get(datetime.now().strftime("%Y-%m-%d"), 0))
    except (OSError, ValueError, KeyError):
        return 0


def _alt_count(name: str) -> None:
    today = datetime.now().strftime("%Y-%m-%d")
    try:
        _ALT_USE[name].write_text(json.dumps({today: alt_used_today(name) + 1}), encoding="utf-8")
    except (OSError, KeyError):
        pass


def gemini_used_today() -> int:
    return alt_used_today("gemini")


def _gemini_count() -> None:
    _alt_count("gemini")


# ---- Gemini の料金(見込み)。agy の stream-json の最後の result にある usage × config の単価。実際の請求は AI Studio で確認(2026-11-26) ----
_GEM_COST = LOGS / "gemini_cost.jsonl"          # 1回ごとの使用量と見込み金額


def _user_env(name: str) -> Optional[str]:
    """Windows のユーザー環境変数(HKCU\\Environment)を直接読む"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            return str(winreg.QueryValueEx(k, name)[0]) or None
    except Exception:  # noqa: BLE001
        return None


def _gem_usage(rel: Optional[str]) -> Optional[dict]:
    """agy のログから使ったトークン数。最後の result が無い(途中で止めた)時は各ステップの合計"""
    try:
        with open(DATA / str(rel or ""), "rb") as fh:
            txt = _dec(fh.read())
    except OSError:
        return None
    res, steps = None, {"input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "cache_read_tokens": 0}
    for ln in txt.splitlines():
        if '"usage"' not in ln:
            continue
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if d.get("event") == "result":
            res = (d.get("result") or {}).get("usage")
        elif d.get("event") == "step_update":
            u = (d.get("step_update") or {}).get("usage") or {}
            for k in steps:
                steps[k] += int(u.get(k) or 0)
    u = res if res and (res.get("input_tokens") or res.get("output_tokens")) else steps
    return u if (u.get("input_tokens") or u.get("output_tokens")) else None


def _gem_price(model: str, cfg: Optional[dict] = None) -> list:
    """モデル名(の一部)で単価 [入力, 出力(考える分込み), キャッシュ読み] (USD/100万トークン) を選ぶ"""
    pr = ((cfg or config()).get("gemini") or {}).get("prices") or {}
    m = (model or "").lower()
    for k, v in pr.items():
        if k != "default" and k.lower() in m:
            return [float(x) for x in v]
    return [float(x) for x in (pr.get("default") or [2.0, 12.0, 0.2])]


def _gem_cost_add(run: dict, pages: Optional[int]) -> None:
    """Gemini の1回が終わった → 使用量と見込み金額を残して、常駐モニターのログに出す"""
    try:
        rel = run.get("log")
        if _GEM_COST.exists() and f'"log": "{rel}"' in _GEM_COST.read_text(encoding="utf-8"):
            return                                   # 同じ回を2度数えない
        u = _gem_usage(rel)
        if not u:
            return
        cfg = config()
        model = run.get("gem_model") or (cfg.get("gemini") or {}).get("model") or "(既定)"
        pi, po, pc = _gem_price(model, cfg)
        i, o, c = int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0), int(u.get("cache_read_tokens") or 0)
        usd = (i * pi + o * po + c * pc) / 1e6
        rec = {"date": str(run.get("started_at") or datetime.now().isoformat())[:10], "at": run.get("started_at"), "model": model,
               "input": i, "output": o, "thinking": int(u.get("thinking_tokens") or 0), "cache": c,
               "usd": round(usd, 4), "pages": pages, "log": rel}
        with _GEM_COST.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        print(f"解析AI料金: 今回 {_money(usd)}(モデル {model}・入力{i:,} 出力{o:,} キャッシュ{c:,}トークン"
              + (f"・読めたページ {pages}" if pages is not None else "") + ")")
        _gem_cost_say("解析AI料金:")
    except Exception as ex:  # noqa: BLE001
        print(f"解析AI料金: 計算できませんでした({ex})")


def _money(usd: float) -> str:
    rate = float(((config().get("gemini") or {}).get("usd_jpy")) or 0)
    return f"${usd:.3f}" + (f"(約{usd * rate:,.0f}円)" if rate else "")


def gem_cost_summary(days: int = 14) -> dict:
    """今日・今月の見込み金額と日別の一覧(常駐モニター用)"""
    recs = []
    try:
        for ln in _GEM_COST.read_text(encoding="utf-8").splitlines():
            try:
                recs.append(json.loads(ln))
            except ValueError:
                pass
    except OSError:
        pass
    today, month = datetime.now().strftime("%Y-%m-%d"), datetime.now().strftime("%Y-%m")
    by = {}
    for r in recs:
        d = by.setdefault(r.get("date") or "", {"date": r.get("date"), "runs": 0, "pages": 0, "usd": 0.0})
        d["runs"] += 1
        d["pages"] += int(r.get("pages") or 0)
        d["usd"] += float(r.get("usd") or 0)
    month_usd = sum(v["usd"] for k, v in by.items() if k.startswith(month))
    tot_runs = sum(v["runs"] for v in by.values())
    avg = (sum(v["usd"] for v in by.values()) / tot_runs) if tot_runs else None
    gc = config().get("gemini") or {}
    budget = float(gc.get("budget_usd") or 0)
    rate = float(gc.get("usd_jpy") or 0)
    t = by.get(today) or {"runs": 0, "pages": 0, "usd": 0.0}
    return {"today_usd": round(t["usd"], 4), "today_runs": t["runs"], "today_pages": t["pages"],
            "month_usd": round(month_usd, 4), "budget_usd": budget or None, "usd_jpy": rate or None,
            "avg_run_usd": round(avg, 4) if avg else None,
            "runs_left": (max(0, int((budget - month_usd) // avg)) if budget and avg else None),
            "days": [{**v, "usd": round(v["usd"], 4)} for k, v in sorted(by.items(), reverse=True)[:days]]}


def _gem_cost_say(head: str) -> None:
    s = gem_cost_summary()
    msg = f"{head} 今日 {_money(s['today_usd'])}({s['today_runs']}回) ・ 今月 {_money(s['month_usd'])}"
    if s.get("budget_usd"):
        msg += f" / 上限 ${s['budget_usd']:.2f}"
        if s.get("runs_left") is not None:
            msg += f" ・ あと約{s['runs_left']}回"
    print(msg + " (見込み。実際の請求は AI Studio の使用量で確認)")


def find_claude(cfg: Optional[dict] = None, name: Optional[str] = None) -> Optional[str]:
    """代わりのAI(Claude または Gemini)のコマンドの場所。無ければ None"""
    cfg = cfg or config()
    key = name or _alt(cfg)
    return _resolve_cmd(str((cfg.get(key) or {}).get("command") or {"gemini": "agy", "chatgpt": "codex"}.get(key, key)))


def ask_claude(reason: str, quiet: bool = False) -> None:
    """ターミナルに質問を出す(答えは console_loop が受ける)。同じ質問は30分に1回まで"""
    import time as _t
    from . import store
    if _STATE.get("engine") or status(lite=True).get("running"):
        return
    todo = store.todo_pages()
    if not todo:
        return
    k = next_ai()
    if k and k != "opencode":                      # 「自動」にしてある次のAIが続きを読む(2026-12-22 ユーザー指示。初期設定では Claude・Gemini はボタンだけ)
        print(f"解析AI: OpenCode が止まったので({reason})、{ai_order.LABEL[k]} で続けます(優先順位の次。残り{len(todo)}ページ)")
        r = start(f"OpenCode の代わり({reason})", todo)
        if not r.get("started"):
            print(f"解析AI: {r.get('message')}")
        return
    # 自動で使える次のAIが無い: ボタンから使えることをログに出すだけ(30分に1回。2026-12-09)
    if _t.time() - _ASK["at"] >= 1800:
        _ASK["at"] = _t.time()
        print(f"解析AI: OpenCode が止まっています({reason})。読み取り待ち {len(todo)} ページ。"
              f"必要ならサーバーPCの常駐モニター「解析AI」の「Claudeで解析する」「Geminiで解析する」から使えます")
    return
    if _ASK["pending"] or (quiet and _t.time() - _ASK["at"] < 1800):
        return
    if not find_claude():
        # 黙って終わらない: チャレンジしたことが分かるように、30分に1回はログに出す(2026-11-16 ユーザー指示)
        print(f"解析AI: OpenCode が止まっています({reason})。Claude に代わりをさせようとしましたが、"
              f"{_alt_label()} が見つからないので代わりはできませんでした({_alt()} コマンドが見つかりません。config/agent.yaml の {_alt()}.command に場所を書けば使えます)")
        _ASK["at"] = _t.time()
        return
    _ASK.update(pending=True, reason=reason, at=_t.time())
    print("")
    print("=" * 70)
    print(f"  解析AI(OpenCode)が止まっています: {reason}。読み取り待ち {len(todo)} ページ")
    print(f"  {_alt_label()}に同じ処理をさせますか?  数字を入れて Enter")
    print("     1 = する   N = しない" if _alt() == "gemini" else "     1 = Sonnet 低(考える深さ 低・速い)   2 = Sonnet 中(考える深さ 中)   N = しない")
    print("=" * 70)
    # 確認の窓は出さない(2026-11-26 ユーザー指示: 窓が行方不明になる。答えは常駐モニター・ターミナルから)


_TOKEN_RE = re.compile(r"トークン|無料枠")


def _ask_popup(reason: str, pages: int) -> None:
    """サーバーのPCにだけ出る Windows の確認の窓。はい = Sonnet 低 / いいえ = Sonnet 中 / キャンセル = しない"""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        text = (f"解析AI(OpenCode)が止まっています: {reason}\n読み取り待ち {pages} ページ\n\n"
                f"{_alt_label()}で代わりに解析しますか?\n\n"
                "  はい …… Sonnet 低(考える深さ 低・速い)\n"
                "  いいえ …… Sonnet 中(考える深さ 中)\n"
                "  キャンセル …… しない(30分後にまだ止まっていれば、また聞きます)")
        r = ctypes.windll.user32.MessageBoxW(None, text, "見積アプリ 解析AI", 0x3 | 0x20 | 0x40000 | 0x2000)   # YESNOCANCEL | QUESTION | TOPMOST | TASKMODAL
    except Exception as ex:  # noqa: BLE001
        print(f"解析AI: 確認の窓を出せませんでした: {ex}")
        return
    if not _ASK["pending"]:                        # 窓を出している間に、ターミナルなどで答え済み
        return
    print({6: "> 1(確認の窓で「はい」)", 7: "> 2(確認の窓で「いいえ」)"}.get(r, "> N(確認の窓で「キャンセル」)"))
    answer({6: "1", 7: "2"}.get(r, "N"))


def use_claude(level: str, why: str, which: Optional[str] = None) -> dict:
    """Claude(Sonnet)で今すぐ解析する(タスクトレイのメニュー「Claudeで解析する」。サーバーのPCからだけ。2026-11-16)。
    level = "low" / "medium"。which = "claude" / "gemini"(トレイで押した方。2026-12-09)。戻り値 {ok, message}"""
    from . import store
    if status(lite=True).get("running"):
        return {"ok": False, "message": "今、解析AIが動いています。終わってから(または止めてから)にしてください"}
    w = which if which in ("claude", "gemini", "chatgpt") else _alt()
    if ai_order.held(w):
        return {"ok": False, "message": ai_order.held(w)}
    if ai_order.load()["mode"][w] == "off":
        return {"ok": False, "message": f"{ai_order.LABEL[w]} は「使わない」にしてあります(常駐モニターの「解析AI → AIの優先順位とアカウント」で変えられます)"}
    if which in ("claude", "gemini", "chatgpt"):
        _STATE["alt"] = which
    if not find_claude():
        nm, key = _alt_label(), _alt()                 # 押した方の名前(消す前に。2026-12-11 「Claude を押したのに Gemini と出る」不具合修正)
        _STATE["alt"] = None
        msg = (f"{nm} のコマンドが見つからないので解析できませんでした"
               + "(常駐モニターの「解析AI → AIの優先順位とアカウント」の「入れてログインする」から入れられます)")
        print(f"解析AI: {msg}")
        return {"ok": False, "message": msg}
    if not _logged_in(w):                          # 入っているだけでは動かない(2026-12-24)
        _STATE["alt"] = None
        return {"ok": False, "message": f"{ai_order.LABEL[w]} にログインしていません。サーバーPCの常駐モニター「解析AI → AIの優先順位とアカウント」の「ログインする」からログインしてください"}
    if status(lite=True).get("running"):
        return {"ok": False, "message": "今、解析AIが動いています。終わってから(または止めてから)にしてください"}
    todo = store.todo_pages()
    if not todo:
        return {"ok": False, "message": "読み取り待ちのページがありません"}
    _ASK["pending"] = False
    _STATE["engine"] = level
    _STATE["stall_retry"] = 0
    nm = _alt_label() if _alt() != "claude" else f"Claude Sonnet(考える深さ {'低' if level == 'low' else '中'})"
    print(f"解析AI: {nm}で解析します({why}。読み取り待ち {len(todo)} ページ。終わったら優先順位どおりに戻ります)")
    r = start(f"{_alt_label()}で解析({why})")
    print(f"解析AI: {r.get('message')}")
    return {"ok": True, "message": r.get("message") or "", "pages": len(todo)}


def answer(text: str) -> None:
    """ターミナルに入れられた答え"""
    t = text.strip().lower()
    if not _ASK["pending"]:
        if t:
            print("(今は質問していません。解析AIの切り替えを聞いた時だけ 1 / 2 / N を入れてください)")
        return
    if t in ("1", "2"):
        _ASK["pending"] = False
        _STATE["engine"] = "low" if t == "1" else "medium"
        _STATE["stall_retry"] = 0
        nm = _alt_label() if _alt() != "claude" else f"Claude Sonnet(考える深さ {'低' if t == '1' else '中'})"
        print(f"解析AI: {nm}で続けます。読み取り待ちが無くなったら OpenCode に戻ります")
        r = start(f"{_alt_label()}で代わりに({_ASK['reason']})")
        print(f"解析AI: {r.get('message')}")
    elif t in ("n", "no", "いいえ", "しない"):
        _ASK["pending"] = False
        print(f"解析AI: {_alt_label()}には切り替えません(30分後にまだ止まっていれば、また聞きます)")
    else:
        print("1 / 2 / N のどれかを入れて Enter を押してください")


def console_loop() -> None:
    """アプリのターミナルに入力された行を受ける(Claude に切り替えるかの答え)"""
    while True:
        try:
            line = sys.stdin.readline()
        except Exception:  # noqa: BLE001
            return
        if line == "":                            # 入力が無い起動(bat 以外)
            return
        try:
            answer(line)
        except Exception as ex:  # noqa: BLE001
            print(f"答えを処理できませんでした: {ex}")


def wake(key: str) -> None:
    """休み中のAIを、今すぐ順番に戻す(人がトークンを足した・ログインし直した時)"""
    ai_order.wake(key)
    if key == "gemini":
        _STATE["gem_off_until"] = 0
        try:
            _GEM_OFF.unlink()
        except OSError:
            pass
    print(f"解析AI: {ai_order.LABEL[key]} を順番に戻しました")


def run_now(key: str, level: str = "low") -> dict:
    """「今すぐ解析」: 選んだAIで、読み取り待ちを今から読む(優先順位は変えない)"""
    from . import store
    if key not in ai_order.KEYS:
        return {"ok": False, "message": "AIの指定が正しくありません"}
    cfg, nm = config(), ai_order.LABEL[key]
    if status(lite=True).get("running"):
        return {"ok": False, "message": "今、解析AIが動いています。終わってから(または止めてから)押してください"}
    if ai_order.held(key):
        return {"ok": False, "message": f"{ai_order.held(key)}。使う時は、チェックを外してください"}
    if ai_order.load(cfg)["mode"][key] == "off":
        return {"ok": False, "message": f"{nm} は「使わない」にしてあります。動作を変えてから押してください"}
    if not (find_command(cfg) if key == "opencode" else find_claude(cfg, key)):
        return {"ok": False, "message": f"{nm} のコマンドが見つかりません"}
    if not _logged_in(key):
        return {"ok": False, "message": f"{nm} にログインしていません。下の「ログインする」からログインしてください"}
    lim = 0 if key == "opencode" else int((cfg.get(key) or {}).get("daily_runs") or 0)
    if lim and alt_used_today(key) >= lim:
        return {"ok": False, "message": f"{nm} は今日の上限({lim}回)に達しています。1日の回数を増やしてから押してください"}
    todo = store.todo_pages()
    if not todo:
        return {"ok": False, "message": "読み取り待ちの図面はありません"}
    print(f"常駐モニター: {nm} で今すぐ解析 が押されました({len(todo)}ページ)")
    if key == "opencode":
        def go():
            ai_order.wake("opencode")
            _STATE.update(engine=None, once="opencode")
            r = start("今すぐ解析(OpenCode)", todo)
            _STATE.pop("once", None)
            if not r.get("started"):
                print(f"解析AI: {r.get('message')}")
    else:
        def go():
            use_claude(level, "常駐モニター", key)
    threading.Thread(target=go, daemon=True).start()
    return {"ok": True, "message": f"{nm} で読み取り待ち {len(todo)} ページの解析を始めます(準備に数十秒)"}


def order_view() -> dict:
    """優先順位の画面用: 順番・動作・今の状態・次に使うAI・下読みの状態"""
    from . import preread
    cfg = config()
    o = ai_order.load(cfg)
    rows = []
    for k in o["order"]:
        cmd = find_command(cfg) if k == "opencode" else find_claude(cfg, k)
        lim = 0 if k == "opencode" else int((cfg.get(k) or {}).get("daily_runs") or 0)
        used = 0 if k == "opencode" else alt_used_today(k)
        r = max(ai_order.rest_until(k), _gem_off_until() if k == "gemini" else 0)
        bad = "コマンドが見つかりません" if not cmd else "ログインしていません" if not _logged_in(k) else f"今日の上限({lim}回)に達しました" if lim and used >= lim else ""
        if k == "gemini" and not bad:
            c = gem_cost_summary()
            if c.get("budget_usd") and c["month_usd"] >= c["budget_usd"]:
                bad = "今月の目安を超えたので、自動では使いません"
        rows.append({"key": k, "label": ai_order.LABEL[k], "code": ai_names.code(f"claude-{(cfg.get(k) or {}).get('model') or 'sonnet'}" if k == "claude" else ((cfg.get(k) or {}).get("model") or "gemini") if k == "gemini" else _gpt_name(cfg) if k == "chatgpt" else (cfg.get("model") or "opencode")), "mode": o["mode"][k], "hold": o["hold"].get(k), "today": k in o["today"], "problem": bad, "used": used, "limit": lim,
                     "rest": datetime.fromtimestamp(r).strftime("%m/%d %H:%M") if r > time.time() else None,
                     "model": str(cfg.get("model") or "") if k == "opencode" else str((cfg.get(k) or {}).get("model") or "既定のモデル")})
    st = status(lite=True)
    run = st.get("last") or {}
    gc = gem_cost_summary() if (cfg.get("gemini") or {}).get("command") else None
    return {"window": ai_window.view(), "rows": rows, "next": next_ai(cfg), "todo": st.get("todo_left"),
            "running": {"label": ai_order.LABEL.get(run.get("engine") or "opencode"), "model": run.get("model"), "since": str(run.get("started_at") or "")[11:16],
                        "progress": st.get("progress")} if st.get("running") else None,
            "num": {"batch_pages": int(cfg.get("batch_pages") or 0), "probe_min": round(_probe_sec() / 60), "budget_usd": float((cfg.get("gemini") or {}).get("budget_usd") or 0)},
            "cost": {"today": _money(gc["today_usd"]), "month": _money(gc["month_usd"])} if gc else None,
            "models": [{"id": m, "code": ai_names.code(m), "note": "学習に使う分類が不明" if not privacy_label(m, cfg) else privacy_label(m, cfg)} for m in dict.fromkeys([str(cfg.get("model") or ""), *_slow_info(cfg)["models"]]) if m], "model": str(cfg.get("model") or ""),
            "model_auto": bool(cfg.get("model_auto", True)), "preread": o["preread"], "preread_state": preread.state()}


def accounts(cfg: Optional[dict] = None) -> list:
    """解析AIごとのアカウント連携の状態(トレイ →「解析AIのアカウント設定」。2026-12-09)。
    分かる範囲で見る: コマンドがあるか・ログインの記録やキーがあるか。最終的に動くかは実際に解析して確かめる"""
    cfg = cfg or config()
    home = Path.home()
    out = []

    def add(key, cmd, login, note, how):
        out.append({"key": key, "label": ai_order.LABEL[key], "command": cmd, "found": bool(cmd), "login": login, "login_note": note, "how": how, "setup": ai_setup.view(key)})
    free = str(cfg.get("model") or "").endswith("-free")
    svc = ai_setup.opencode_services(home / ".local" / "share" / "opencode" / "auth.json")
    add("opencode", find_command(cfg), free or bool(svc),
        ("無料モデル(…-free)を使うので、ログインは要りません" if free else "ログインの記録あり" if svc else "ログインの記録なし") + (f"。登録してあるキー: {'、'.join(svc)}" if svc else ""),
        "無料モデルの間は、何もしなくて使えます。無料枠が切れた時は、時間がたって戻るのを待つか、下の Claude などを使ってください" if free
        else "「キーを入れる」から、使うサービスを選んでログインします")
    if svc:
        out[-1]["keys"] = svc
    cred = home / ".claude" / ".credentials.json"
    key = os.environ.get("ANTHROPIC_API_KEY") or _user_env("ANTHROPIC_API_KEY")
    add("claude", find_claude(cfg, "claude"), bool(cred.exists() or key),
        "ログインの記録あり" if cred.exists() else "ANTHROPIC_API_KEY あり(使った分だけ料金がかかります)" if key else "ログインの記録なし",
        "ボタンを押すとターミナルが開き、続けてブラウザーでログインできます")
    gkey = os.environ.get("GEMINI_API_KEY") or _user_env("GEMINI_API_KEY")
    gset = home / ".gemini" / "antigravity-cli" / "settings.json"
    try:
        api_mode = '"modelProvider": "gemini"' in gset.read_text(encoding="utf-8").replace("'", '"').replace('":"', '": "')
    except OSError:
        api_mode = False
    add("gemini", find_claude(cfg, "gemini"), bool(gkey) if api_mode else None,
        ("有料APIキー(GEMINI_API_KEY)あり" if gkey else "有料APIキーのモードなのに GEMINI_API_KEY がありません") if api_mode
        else "Googleアカウントでのログイン(アプリからは確かめられません。agy を起動して確認)",
        "ボタンを押すと agy が起動し、Google のアカウントでログインできます。有料の APIキーで使う時は、PowerShell で  setx GEMINI_API_KEY \"キー\"  → 見積アプリを再起動")
    gpt = _logged_in("chatgpt")
    add("chatgpt", find_claude(cfg, "chatgpt"), gpt, "ログインの記録あり" if gpt else "ログインの記録なし",
        "ボタンを押すとターミナルが開き、続けてブラウザーでログインできます")
    return out


def open_login(key: str, act: str = "login") -> dict:
    """入れる・ログインする・キーを消す のターミナルを開く(サーバーPCの画面に出る。2026-12-09、2026-12-24 に作り直し)"""
    if key not in ai_order.KEYS:
        return {"ok": False, "message": "AIの指定が正しくありません"}
    cfg = config()
    return ai_setup.open_window(key, act, find_command(cfg) if key == "opencode" else find_claude(cfg, key))


# ───────── 図面以外の作業を解析AIに頼む(見積書フォーマットの解析など。2026-12-21 ユーザー指示「アプリ側で頼んで結果を反映。全自動で」) ─────────
_TASKS: dict = {}            # tag -> {"proc", "started_at", "log"}


def task_running(tag: str) -> bool:
    t = _TASKS.get(tag)
    return bool(t and t["proc"].poll() is None)


def run_task(tag: str, message: str, on_done=None, max_minutes: float = 30) -> dict:
    """OpenCode を1回だけ裏で起動して message を頼む(図面の解析とは別に動く。同じ tag は同時に1つ)。
    終わったら on_done(returncode, log_rel, stopped) を呼ぶ。モデル・許可・文字コードの扱いは図面の解析と同じ"""
    cfg = config()
    if task_running(tag):
        return {"started": False, "message": "この作業は解析AIが作業中です(終わると自動で反映します)", "running": True}
    if ai_order.held("opencode"):
        return {"started": False, "message": f"{ai_order.held('opencode')}。使う時は、アカウント設定でチェックを外してください"}
    exe = find_command(cfg)
    if not exe:
        return {"started": False, "message": f"{cfg.get('command') or 'opencode'} が見つかりません(初期設定で OpenCode を入れてください)"}
    now = datetime.now()
    LOGS.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^0-9A-Za-z_-]", "_", tag)[:40]
    log = LOGS / f"agent_task_{safe}_{now:%Y%m%d_%H%M%S}.log"
    perm = {"*": "allow", "read": "allow", "edit": "allow", "bash": "allow", "webfetch": "allow", "external_directory": "allow", "doom_loop": "allow"}
    env = {**ai_env(), "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "QUOTE_AI_MODEL": str(cfg.get("model") or "opencode")}
    if cfg.get("allow_all", True):
        env.update(OPENCODE_PERMISSION=json.dumps(perm), OPENCODE_CONFIG_CONTENT=json.dumps({"permission": perm}))
    if str(cfg.get("model") or "").startswith("lmstudio/"):
        lc = _write_local_config(cfg, list(dict.fromkeys(lmstudio_models(cfg) + [cfg["model"]])))
        if lc:
            env["OPENCODE_CONFIG"] = str(lc)
    args = [exe, *[str(a) for a in (cfg.get("args") or [])]]
    if cfg.get("model"):
        args += ["--model", str(cfg["model"])]
        v = variant_of(cfg)
        effs = model_info(str(cfg["model"])).get("efforts")
        if v and (not effs or v in effs):
            args += ["--variant", v]
    args.append(message)
    wd = str(ai_dir(cfg))
    cmd = args
    if sys.platform == "win32" and cfg.get("utf8_console", True):
        a2 = [a.replace('"', "'").replace("%", "％") for a in args]
        cmd = 'cmd /d /s /c "' + ('pushd "' if wd.startswith("\\\\") else 'cd /d "') + wd + '" && chcp 65001 >nul && ' + subprocess.list2cmdline(a2) + '"'
    flags = 0x08000000 if sys.platform == "win32" else 0
    lf = log.open("wb")
    try:
        proc = subprocess.Popen(cmd, cwd=wd, stdout=lf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=flags, env=env,
                                **({} if sys.platform == "win32" else {"start_new_session": True}))
    except OSError as ex:
        lf.close()
        return {"started": False, "message": f"解析AIを起動できませんでした: {ex}"}
    rel = log.relative_to(DATA).as_posix()
    _TASKS[tag] = {"proc": proc, "started_at": now.isoformat(timespec="seconds"), "log": rel}
    _write_run({"event": "task_start", "tag": tag, "log": rel, "model": cfg.get("model"), "pid": proc.pid, "at": now.isoformat(timespec="seconds")})
    print(f"解析AI(別の作業): {tag} を頼みました  モデル {cfg.get('model') or '(OpenCode の設定のまま)'}")

    def _wait():
        stopped = None
        try:
            rc = proc.wait(timeout=max_minutes * 60 if max_minutes else None)
        except subprocess.TimeoutExpired:
            _kill_tree(proc.pid)
            rc = proc.wait()
            stopped = f"{int(max_minutes)}分を超えたので止めました"
        lf.close()
        _write_run({"event": "task_end", "tag": tag, "log": rel, "returncode": rc, "stopped": stopped, "at": datetime.now().isoformat(timespec="seconds")})
        ai_usage.note("task", "opencode", wd, now.timestamp(), str(cfg.get("model") or ""), tag)
        print(f"解析AI(別の作業): {tag} が終わりました" + (f"({stopped})" if stopped else ""))
        if on_done:
            try:
                on_done(rc, rel, stopped)
            except Exception as ex:  # noqa: BLE001
                print(f"解析AIの結果を反映できませんでした(アプリの修正が必要): {tag}: {ex}")
    threading.Thread(target=_wait, daemon=True).start()
    return {"started": True, "message": "解析AIに頼みました。終わると自動で反映します", "log": rel}
