"""解析AIの略称(2026-12-22 ユーザー指示「知ってる人が見ればわかる略称で表示。一覧表で一致できればいい」)

- 図面のデータ(extraction.by)は元の名前のまま。画面に出す時だけ略称にする(書き換えないので重くならない)
- 形: [経由/]AI+版  例 oc/ds4.1 ・ oc/ms1.1 ・ gm3.8 ・ cs5.5。経由は oc = opencode、lm = LM Studio
- 書き方の違い(「opencode deepseek-…」「…-free」「(目視・日付)」「(今日 2回目)」)は同じAIにそろえる
- 同じ略称になる別のモデルは -2・-3 を付ける。知らないモデルは名前の頭文字から自動で割り振り、一度決めた略称は変えない(db/ai_names.json)
- 一覧表は 常駐モニター →「解析AI → AIの略称一覧」"""
from __future__ import annotations

import json
import re
import threading
import unicodedata
from datetime import datetime
from typing import Optional

from .paths import DATA

FILE = DATA / "db" / "ai_names.json"
UNKNOWN = "靴屋の小人"
FAMILY = (("sonnet", "cs"), ("opus", "co"), ("haiku", "ch"), ("fable", "cf"), ("mythos", "cm"), ("claude", "cl"), ("deepseek", "ds"), ("muse", "ms"),
          ("gemini", "gm"), ("gemma", "ga"), ("chatgpt", "oa"), ("gpt", "oa"), ("openai", "oa"), ("codex", "oa"), ("glm", "gl"), ("qwen", "qw"), ("llama", "ll"),
          ("mistral", "mi"), ("nemotron", "nm"), ("grok", "gk"), ("kimi", "km"), ("minimax", "mx"), ("sarashina", "sr"), ("hy", "hy"))
NOISE = {"free", "contributor", "preview", "latest", "auto", "low", "medium", "high", "max", "opencode", "lmstudio", "claude", "openai", "antigravity", "agy", "model"}
_LOCK = threading.RLock()
_D: Optional[dict] = None
_MEMO: dict = {}


def _tidy(names) -> list:
    """一覧表に出す元の名前: 同じモデルは1つだけ。「(今日 2回目)」「(考える深さ low)」「(目視・日付)」は付けない(2026-12-25 ユーザー指示)"""
    ns = [re.sub(r"\s*[(（][^)）]*[)）]?", "", str(n)).strip() or str(n).strip() for n in names or []]
    ns = [n for n in ns if n]
    return [min(ns, key=lambda n: ("/" not in n, len(n)))] if ns else []      # 正式な名前(opencode/…)が先。無ければ一番短い書き方


def _load() -> dict:
    global _D
    if _D is None:
        try:
            d = json.loads(FILE.read_text(encoding="utf-8"))
            _D = d if isinstance(d, dict) and isinstance(d.get("codes"), dict) else {"codes": {}}
        except (OSError, ValueError):
            _D = {"codes": {}}
        _D.setdefault("seen", {})
        for v in _D["seen"].values():             # 前の版が残した重複を片付ける
            v["names"] = _tidy(v.get("names"))
    return _D


def _save() -> None:
    try:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(_D, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(FILE)
    except OSError as ex:
        print(f"AIの略称の一覧を保存できませんでした(表示は続けます): {ex}")


def _parse(raw: str) -> Optional[tuple]:
    """元の名前 → (同じAIにそろえた名前, 略称のもと)。AIの名前ではない物(人・流用・日本語の名前)は None"""
    s = unicodedata.normalize("NFKC", raw).strip().lower()
    s = re.sub(r"\([^)]*\)", " ", s).strip()
    if not s:
        return ("opencode", "oc") if "opencode" in raw.lower() else None
    if re.search(r"[^\x00-\x7f]", s) or not re.search(r"[a-z]", s):
        return None
    route = "oc/" if re.match(r"opencode\b", s) or re.search(r"-free\b", s) else "lm/" if s.startswith("lmstudio") else ""
    s = re.sub(r"^(opencode|lmstudio)\b[/ ]*", "", s).split("/")[-1].strip()
    if not s:
        return ("opencode", "oc") if route == "oc/" else ("lmstudio", "lm")
    if any(k in s for k in ("claude", "sonnet", "opus", "haiku", "fable", "mythos")):
        s = re.sub(r"(?<!\d)(\d{1,2})[- ](\d{1,2})(?![\d.b])", r"\1.\2", s)      # claude-sonnet-5-5 = 5.5
    fam = next((c for k, c in FAMILY if re.search(rf"(?<![a-z]){k}", s)), None) or ("oa" if re.search(r"(?<![a-z0-9])o\d", s) else None)
    ver = next((m.group(1) for m in re.finditer(r"(?<![\d.])(\d+(?:\.\d+)*)(b?)(?![\d.])", s) if len(m.group(1)) < 6 and not m.group(2)), "")
    words = [w for w in re.findall(r"[a-z]+", re.sub(r"\d+(?:\.\d+)*b\b", " ", s)) if w not in NOISE and w != "v"]
    if not fam:
        fam = (words[0][0] + words[1][0]) if len(words) > 1 else (words[0][:2] if words else "xx")
    key = route + " ".join(sorted(set(words), key=words.index)) + (" " + ver if ver else "")
    return key, route + fam + ver


def code(raw, register: bool = True) -> str:
    """元の名前 → 画面に出す略称"""
    raw = str(raw or "").strip()
    if not raw:
        return ""
    if raw in _MEMO:
        return _MEMO[raw]
    if raw == "AI":
        return UNKNOWN
    if raw.startswith("流用("):                       # どの図面からかは「流用」の印に出るので、名前は短く(2026-12-22)
        return "流用"
    with _LOCK:
        d = _load()
        if raw in d["codes"].values():                # もう略称になっている
            return raw
        p = _parse(raw)
        if not p:
            return raw
        key, base = p
        c = d["codes"].get(key)
        if not c:
            used, c, n = set(d["codes"].values()), base, 2
            while c in used:
                c, n = f"{base}-{n}", n + 1
            if not register:
                return base
            d["codes"][key] = c
        if register:
            seen = d["seen"].setdefault(key, {"names": [], "first": datetime.now().isoformat(timespec="minutes")})
            names = _tidy([*seen["names"], raw])
            if names != seen["names"]:
                seen["names"] = names
                _save()
            _MEMO[raw] = c
        return c


_WHO = re.compile("|".join(k for k, _ in FAMILY if len(k) > 2), re.I)
_TXT = re.compile(r"(?:(?:opencode|lmstudio)[/ ])?(?:[\w.]+-)?(?:" + "|".join(k for k, _ in FAMILY if len(k) > 2) + r")(?:[-.]?[A-Za-z0-9]+)*(?: ?\((?:agy|Sonnet)\))?|opencode(?:/[\w.-]+)?", re.I)


def who(raw) -> str:
    """「だれ」の欄: AIの名前だけ略称に(user・人 などはそのまま)"""
    raw = str(raw or "")
    if raw == "統括AI(Claude)":
        return "統括AI(cl)"
    return code(raw) if _WHO.search(raw) or raw == "AI" else raw


def text(s: str) -> str:
    """文章・ログの中のAIの名前を略称に"""
    return _TXT.sub(lambda m: code(m.group(0), register=False), s)


def deep(o, skip=("models", "model", "recommended", "zero_models", "catalog", "codes", "engine", "now", "selected", "key", "alt", "log")):
    """画面に返す辞書の中の文章を全部 略称に。選ぶ・送り返すのに要る名前(skip)はそのまま"""
    if isinstance(o, str):
        return text(o)
    if isinstance(o, dict):
        return {k: v if k in skip else deep(v, skip) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [deep(v, skip) for v in o]
    return o


def mask_ext(ext: Optional[dict]) -> dict:
    ext = dict(ext or {})
    for k in ("by", "by_before"):
        if ext.get(k):
            ext[k] = code(ext[k])
    return ext


def mask_edits(rows) -> list:
    return [{**r, **{k: who(r[k]) for k in ("by", "from_by") if isinstance(r.get(k), str)}} if isinstance(r, dict) else r for r in rows or []]


def mask_rec(rec: dict) -> dict:
    """図面のデータを画面へ返す時の写し(元のデータは変えない)"""
    out = {**rec, "extraction": mask_ext(rec.get("extraction"))}
    for k in ("fact_edits", "adjust_history", "reanalyze_history"):
        if out.get(k):
            out[k] = mask_edits(out[k])
    if isinstance(rec.get("ai_estimate"), dict) and rec["ai_estimate"].get("by"):
        out["ai_estimate"] = {**rec["ai_estimate"], "by": who(rec["ai_estimate"]["by"])}
    return out


def table(counts: Optional[dict] = None) -> list:
    """一覧表(常駐モニター): 略称 → 元の名前・図面の数"""
    counts = counts or {}
    with _LOCK:
        d = _load()
        rows = [{"code": c, "key": k, "names": list((d["seen"].get(k) or {}).get("names") or []), "first": (d["seen"].get(k) or {}).get("first"),
                 "n": int(counts.get(c) or 0)} for k, c in d["codes"].items()]
    rows.append({"code": UNKNOWN, "key": "", "names": ["モデル名の申告が無いAI"], "first": None, "n": int(counts.get(UNKNOWN) or 0)})
    return sorted(rows, key=lambda r: (-r["n"], r["code"]))
