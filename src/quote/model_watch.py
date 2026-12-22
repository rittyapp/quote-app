"""OpenCode の無料モデルの一覧を、アプリが1日1回確かめる(2026-11-19 ユーザー指示。AIにはさせない)。

- `opencode models opencode --refresh` で一覧を新しくし(models.dev から。トークンは使わない)、前回と比べる
- 増えた・無くなったモデルを logs/model_history.jsonl に残す(終了予定は出さない。2026-11-19 ユーザー指示)
- 今のモデル(config/agent.yaml の model)が一覧から無くなった時は、常駐モニターの「解析AI」と見積一覧の下に赤で出す
- 切り替えは人がする(自動では切り替えない)
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from .paths import CACHE, LOGS

STATE_F = CACHE / "model_watch.json"
HIST_F = LOGS / "model_history.jsonl"
EVERY_H = 20            # この時間より前に確かめていれば、もう一度はしない(1日1回)
_LOCK = threading.Lock()


def _load() -> dict:
    try:
        return json.loads(STATE_F.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(st: dict) -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    tmp = STATE_F.with_suffix(".tmp")
    import time as _t
    for i in range(5):                     # NAS で使用中の時は少し待って書き直す。書けなくても次の確認で書く(2026-12-11 赤字を出さない)
        try:
            tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(STATE_F)
            return
        except OSError:
            _t.sleep(0.5 * (i + 1))


def _models_file() -> Optional[Path]:
    """OpenCode のモデル一覧のキャッシュ(版によって置き場所が違うので、新しい方)"""
    home = Path.home()
    c = [p for p in (home / ".cache" / "opencode" / "models.json", home / ".local" / "share" / "opencode" / "models.json") if p.exists()]
    return max(c, key=lambda p: p.stat().st_mtime) if c else None


def free_models() -> dict:
    """{"opencode/xxx-free": {name, image, tools, deprecated}}"""
    f = _models_file()
    if not f:
        return {}
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for mid, m in ((d.get("opencode") or {}).get("models") or {}).items():
        if not str(mid).endswith("-free"):
            continue
        out[f"opencode/{mid}"] = {"name": m.get("name") or mid,
                                  "image": "image" in ((m.get("modalities") or {}).get("input") or []),
                                  "tools": bool(m.get("tool_call")), "deprecated": m.get("status") == "deprecated"}
    return out


def _refresh() -> tuple:
    """opencode に一覧を取り直させる。(できたか, 説明)"""
    from . import agent_runner
    exe = agent_runner.find_command()
    if not exe:
        return False, "OpenCode が見つかりません"
    args = [exe, "models", "opencode", "--refresh"]
    kw = {}
    if sys.platform == "win32":
        kw["creationflags"] = 0x08000000                 # CREATE_NO_WINDOW(ターミナルを出さない)
        if str(exe).lower().endswith((".cmd", ".bat")):
            args = ["cmd", "/d", "/c", *args]
    try:
        cp = subprocess.run(args, capture_output=True, timeout=180, stdin=subprocess.DEVNULL, **kw)
    except (OSError, subprocess.TimeoutExpired) as ex:
        return False, f"一覧を取り直せませんでした({type(ex).__name__})。前の一覧で比べます"
    if cp.returncode != 0 and b"--refresh" in (cp.stderr or b"") + (cp.stdout or b""):
        # 新しい OpenCode(2.6 以降)には --refresh が無い(2026-12-19 DESKTOP-7UMV88I で「Unrecognized flag: --refresh」)。付けずに取り直す
        args = [a for a in args if a != "--refresh"]
        try:
            cp = subprocess.run(args, capture_output=True, timeout=180, stdin=subprocess.DEVNULL, **kw)
        except (OSError, subprocess.TimeoutExpired) as ex:
            return False, f"一覧を取り直せませんでした({type(ex).__name__})。前の一覧で比べます"
    if cp.returncode != 0:
        err = (cp.stderr or cp.stdout or b"").decode("utf-8", "replace").strip().splitlines()
        return False, f"一覧を取り直せませんでした({(err[-1] if err else cp.returncode)})。前の一覧で比べます"
    return True, "取り直しました"


def _state_of(model: str, cat: dict) -> str:
    if not model.startswith("opencode/"):
        return "other"                                   # LM Studio など(この確認の対象外)
    if model not in cat:
        return "gone"
    return "ok"                                          # 終了予定は知らせない(使えなくなった=一覧から無くなった時だけ。2026-11-19 ユーザー指示)


def check(force: bool = False, by: str = "自動") -> dict:
    """1日1回(force なら今すぐ)。変わった所があれば履歴に残す"""
    from . import agent_runner
    with _LOCK:
        st = _load()
        last = st.get("checked_at")
        if not force and last:
            try:
                if (datetime.now() - datetime.fromisoformat(last)).total_seconds() < EVERY_H * 3600:
                    return view()
            except ValueError:
                pass
        ok, msg = _refresh()
        cat = free_models()
        now = datetime.now().isoformat(timespec="seconds")
        model = str(agent_runner.config().get("model") or "")
        if not cat:
            st.update(checked_at=now, refresh_ok=False, message="OpenCode のモデル一覧が読めませんでした(" + msg + ")")
            _save(st)
            print(f"モデル一覧の確認: {st['message']}")
            return view()
        prev = st.get("snapshot")
        cur = _state_of(model, cat)
        e = {"at": now, "by": by, "count": len(cat), "current": model, "current_state": cur}
        if prev is None:
            e["first"] = True
            e["models"] = sorted(cat)
        else:
            e["added"] = sorted(set(cat) - set(prev))
            e["removed"] = sorted(set(prev) - set(cat))
        changed = prev is None or e.get("added") or e.get("removed") or cur != st.get("current_state")
        if changed:
            LOGS.mkdir(parents=True, exist_ok=True)
            with open(HIST_F, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(e, ensure_ascii=False) + "\n")
        st.update(checked_at=now, refresh_ok=ok, message=msg, snapshot=cat, current=model, current_state=cur)
        _save(st)
        agent_runner._CAT["at"] = 0.0                    # 進捗ページのモデル一覧も新しくする
        agent_runner._SLOW["val"] = None
        if changed and prev is not None:
            print("モデル一覧が変わりました: " + _brief(e))
        if cur == "gone":
            print(f"※今のモデル {model} が一覧から無くなりました。常駐モニターの「解析AI → 今の作業と出力」で切り替えてください")
        return view()


def _brief(e: dict) -> str:
    p = []
    if e.get("first"):
        p.append(f"最初の記録(無料モデル {e.get('count')} 個)")
    if e.get("added"):
        p.append("増えた: " + ", ".join(e["added"]))
    if e.get("removed"):
        p.append("無くなった: " + ", ".join(e["removed"]))
    if not p:
        p.append({"ok": "今のモデルは使えます", "gone": "今のモデルが一覧に無い",
                  "other": "今のモデルは OpenCode 以外"}.get(e.get("current_state"), ""))
    return " / ".join(p)


def history(n: int = 15) -> list:
    try:
        lines = [l for l in HIST_F.read_text(encoding="utf-8").splitlines() if l.strip()]
    except OSError:
        return []
    out = []
    for l in reversed(lines[-n:]):
        try:
            e = json.loads(l)
        except ValueError:
            continue
        if not e.get("first") and not e.get("added") and not e.get("removed") and e.get("current_state") in ("ok", "deprecated", None):
            continue                                     # 終了予定だけの記録は出さない(2026-11-19)
        out.append({**{k: v for k, v in e.items() if k not in ("models", "deprecated")}, "brief": _brief(e)})
    return out


def view() -> dict:
    """画面用(軽い。ファイルを読むだけ)"""
    from . import agent_runner
    st = _load()
    model = str(agent_runner.config().get("model") or "")
    cat = st.get("snapshot") or {}
    cur = _state_of(model, cat) if cat else None          # モデルを人が切り替えた直後も正しく出す
    h = history()
    seen = st.get("seen_at") or ""
    unseen = sum(1 for e in h if not e.get("first") and (e.get("added") or e.get("removed")) and e["at"] > seen)
    return {"checked_at": st.get("checked_at"), "refresh_ok": st.get("refresh_ok"), "message": st.get("message"),
            "current": model, "current_state": cur, "unseen": unseen, "history": h,
            "free_count": sum(1 for m in cat.values() if not m.get("deprecated"))}


def notice() -> dict:
    """一覧の下の1行・タブの印用(とても軽い)"""
    v = view()
    return {"current_state": v["current_state"], "current": v["current"], "unseen": v["unseen"]}


def mark_seen() -> dict:
    with _LOCK:
        st = _load()
        st["seen_at"] = datetime.now().isoformat(timespec="seconds")
        _save(st)
    return view()


def loop() -> None:
    """アプリの裏で1時間ごとに見て、前の確認から20時間たっていれば確かめる(= 1日1回)"""
    time.sleep(90)                                       # 起動直後の取り込み・解析の起動とぶつからないように
    while True:
        try:
            check()
        except Exception as ex:  # noqa: BLE001
            print(f"モデル一覧の確認でエラー: {type(ex).__name__}: {ex}")
        time.sleep(3600)
