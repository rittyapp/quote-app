"""解析AIを使う順番と動作(2026-12-22 ユーザー指示)。常駐モニター →「解析AI → AIの優先順位とアカウント」で決める。

- 順番: 上から順に、使える物を使う。上のAIがトークン切れ・応答なしで止まったら、次の「自動」のAIが続きを読む。
  休む時間が過ぎたら、次の区切り(数ページごと)で上のAIに戻る
- 動作: auto = 順番が来たら自動で使う / manual = ボタンを押した時だけ / off = 使わない
- 今日だけ自動: 「ボタンを押した時だけ」のAIを、その日の終わりまで自動にする。日付が変わると元に戻る
- 数の設定(1日の回数・1回の枚数・休む時間・Gemini の今月の目安)もここで持ち、config/agent.yaml より優先する
- 初期設定は今までどおり: OpenCode = 自動、Claude・Gemini・ChatGPT = ボタンを押した時だけ(2026-12-08/09 ユーザー指示。ChatGPT は 2026-12-24 に追加)
- 下読み(アプリの OCR)は順番に入らない。図番と材質だけを AI の前に読む物で、図面全体は読めないため。使う・使わないだけを選ぶ
設定は db/ai_order.json、休んでいる期限は logs/ai_rest.json(どちらも GitHub に入れない)"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from typing import Optional

from .paths import DATA

FILE = DATA / "db" / "ai_order.json"
REST = DATA / "logs" / "ai_rest.json"
KEYS = ("opencode", "claude", "gemini", "chatgpt")
LABEL = {"opencode": "OpenCode", "claude": "Claude(Sonnet)", "gemini": "Gemini(agy)", "chatgpt": "ChatGPT(Codex)"}
MODES = ("auto", "manual", "off")
# 数の設定: 名前 -> (最小, 最大, 小数か)。None = config/agent.yaml のまま
NUMS = {"claude_runs": (0, 99, False), "gemini_runs": (0, 99, False), "chatgpt_runs": (0, 99, False), "batch_pages": (1, 20, False), "probe_min": (5, 720, False), "budget_usd": (0, 1000, True)}
NUM_LABEL = {"claude_runs": "Claude の1日の回数", "gemini_runs": "Gemini の1日の回数", "chatgpt_runs": "ChatGPT の1日の回数", "batch_pages": "1回に渡す枚数", "probe_min": "休む時間(分)", "budget_usd": "Gemini の今月の目安(ドル)"}


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")
_LOCK = threading.RLock()
_REST: Optional[dict] = None


def _read(p) -> dict:
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _holds(d: dict) -> dict:
    """「この時刻まで使わない」の印のうち、まだ効いている物 {key: "2026-12-25T10:00" か ""(チェックを外すまで)}"""
    h = d.get("hold") if isinstance(d.get("hold"), dict) else {}
    out = {}
    for k in KEYS:
        try:
            if k in h and (not h[k] or datetime.fromisoformat(str(h[k])) > datetime.now()):
                out[k] = str(h[k] or "")
        except ValueError:
            pass
    return out


def held(key: str) -> Optional[str]:
    """今、人が使わないようにしているAIなら、その説明。使ってよければ None"""
    h = _holds(_read(FILE))
    if key not in h:
        return None
    return f"{LABEL[key]} は {datetime.fromisoformat(h[key]):%m/%d %H:%M} まで使わない設定です" if h[key] else f"{LABEL[key]} は、チェックを外すまで使わない設定です"


def load(cfg: Optional[dict] = None) -> dict:
    """{"order": [...], "mode": {...}, "preread": bool}。欠けている・知らない値は初期設定で補う"""
    d = _read(FILE)
    first = ("gemini", "opencode", "claude", "chatgpt") if ((cfg or {}).get("gemini") or {}).get("always") else KEYS   # 前の設定(agent.yaml の gemini.always)
    order = [k for k in dict.fromkeys(d.get("order") or []) if k in KEYS]
    order += [k for k in first if k not in order]
    base = {"opencode": "auto", "claude": "manual", "gemini": "auto" if first[0] == "gemini" else "manual", "chatgpt": "manual"}
    m = d.get("mode") if isinstance(d.get("mode"), dict) else {}
    mode = {k: m[k] if m.get(k) in MODES else base[k] for k in KEYS}
    t = d.get("today") if isinstance(d.get("today"), dict) else {}
    today = {k: t[k] for k in KEYS if t.get(k) == _today() and mode[k] == "manual"}
    n = d.get("num") if isinstance(d.get("num"), dict) else {}
    hold = _holds(d)                               # この間は、ボタンでも使わない(2026-12-24 ユーザー指示)
    return {"order": order, "mode": mode, "today": today, "hold": hold, "now": {k: "off" if k in hold else "auto" if k in today else mode[k] for k in KEYS},   # now = 今日だけ自動 を入れた、今の動作
            "num": {k: n[k] for k in NUMS if isinstance(n.get(k), (int, float))}, "preread": d.get("preread") is not False}


def overlay(cfg: dict) -> dict:
    """画面で決めた数を、config/agent.yaml の設定に重ねる"""
    n = load(cfg)["num"]
    for k in ("claude", "gemini", "chatgpt"):
        if f"{k}_runs" in n:
            cfg[k] = {**(cfg.get(k) or {}), "daily_runs": n[f"{k}_runs"]}
    if "budget_usd" in n:
        cfg["gemini"] = {**(cfg.get("gemini") or {}), "budget_usd": n["budget_usd"]}
    for k in ("batch_pages", "probe_min"):
        if k in n:
            cfg[k] = n[k]
    return cfg


def save(order=None, mode=None, preread=None, cfg: Optional[dict] = None, today=None, num=None, hold=None) -> dict:
    with _LOCK:
        d = load(cfg)
        if order is not None:
            if sorted(order) != sorted(KEYS):
                raise ValueError("AIの順番の指定が正しくありません")
            d["order"] = list(order)
        for k, v in (mode or {}).items():
            if k not in KEYS or v not in MODES:
                raise ValueError("AIの動作の指定が正しくありません")
            d["mode"][k] = v
        if preread is not None:
            d["preread"] = bool(preread)
        for k, on in (today or {}).items():
            if k not in KEYS:
                raise ValueError("AIの指定が正しくありません")
            d["today"].pop(k, None)
            if on:
                d["today"][k] = _today()
        for k, v in (num or {}).items():
            if k not in NUMS:
                raise ValueError("数の設定の指定が正しくありません")
            lo, hi, dec = NUMS[k]
            try:
                f = float(v)
            except (TypeError, ValueError):
                raise ValueError(f"{NUM_LABEL[k]} は数で入れてください") from None
            if not lo <= f <= hi or (not dec and f != int(f)):
                raise ValueError(f"{NUM_LABEL[k]} は {lo}〜{hi} の{'数' if dec else '整数'}で入れてください")
            d["num"][k] = f if dec else int(f)
        for k, v in (hold or {}).items():               # None = 外す / "" = 外すまで / 時刻 = その時刻まで
            if k not in KEYS:
                raise ValueError("AIの指定が正しくありません")
            d["hold"].pop(k, None)
            if v is None:
                continue
            try:
                if v and datetime.fromisoformat(str(v)) <= datetime.now():
                    raise ValueError("その時刻はもう過ぎています")
            except TypeError:
                raise ValueError("年月日と時刻を入れてください") from None
            d["hold"][k] = str(v)
        d.pop("now", None)
        d["at"] = datetime.now().isoformat(timespec="seconds")
        FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(FILE)
    print("解析AIの順番: " + " → ".join(f"{LABEL[k]}({ {'auto': '自動', 'manual': 'ボタンだけ', 'off': '使わない'}[d['mode'][k]]}{'・今日だけ自動' if k in d['today'] else ''})" for k in d["order"])
          + "".join(f" ・ {held(k)}" for k in d["hold"])
          + "".join(f" ・ {NUM_LABEL[k]} {v:g}" for k, v in d["num"].items()) + f" ・ 下読み {'使う' if d['preread'] else '使わない'}")
    return load(cfg)


def rest(key: str, until: float, why: str = "") -> None:
    """トークン切れ・応答なしのAIを、until(時刻の秒)まで順番から外す。アプリを起動し直しても残す"""
    global _REST
    with _LOCK:
        d = _rests()
        d[key] = {"until": until, "why": str(why)[:200]}
        _put(d)


def wake(key: str) -> None:
    with _LOCK:
        d = _rests()
        if d.pop(key, None):
            _put(d)


def _rests() -> dict:
    global _REST
    if _REST is None:
        _REST = _read(REST)
    return _REST


def _put(d: dict) -> None:
    try:
        REST.parent.mkdir(parents=True, exist_ok=True)
        REST.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    except OSError as ex:
        print(f"解析AIの休む期限を保存できませんでした(動作は続けます): {ex}")


def rest_until(key: str) -> float:
    """休んでいる期限(秒)。休んでいなければ 0"""
    with _LOCK:
        try:
            u = float((_rests().get(key) or {}).get("until") or 0)
        except (TypeError, ValueError):
            u = 0.0
    return u if u > time.time() else 0.0


def pick(ready, cfg: Optional[dict] = None) -> Optional[str]:
    """今使うAI。ready(key) = そのAIが使えるか。「自動」の中で、上から順に最初に使える物。無ければ None"""
    s = load(cfg)
    return next((k for k in s["order"] if s["now"][k] == "auto" and not rest_until(k) and ready(k)), None)
