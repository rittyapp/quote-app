"""客先マスタ(db/customers.yaml。GitHub に入らない本物の客先。config/customers.yaml は架空のひな形)の自動登録(ユーザー指示 2026-10-23)。

読み取りAIが図面の客先(header.customer)を書いた後、マスタに無い客先をアプリが見つけたら、その場でマスタの末尾に足す。
- 足すだけ(追記)。既にある行・コメントは変えない。足した行には `auto: <日時>` と「要確認」の印を付ける。
- 名前・別名(aliases)のどれかに、記号や「株式会社」などを除いて一致すれば「ある」とみなす。
- 図面の「要確認」に AI が書いた「客先〇〇が客先マスタに無い」は、登録したら確認済みに移す(理由は quality.resolved_reasons に残す)。
"""
from __future__ import annotations

import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional

import yaml

from . import fresh
from .paths import DATA

FILE = DATA / "db" / "customers.yaml"            # 本物の客先(2026-12-20: GitHub に客先名を入れない指示で config から移した)
LEGACY = DATA / "config" / "customers.yaml"      # 以前の場所。GitHub にはひな形だけが入る
SAMPLE_MARK = "# SAMPLE:"


def migrate() -> bool:
    """以前の config/customers.yaml に本物の客先が入っていたら db/customers.yaml へ移し、config 側はひな形に戻す(GitHub へ送っても本物が出ない)"""
    try:
        old = LEGACY.read_text(encoding="utf-8")
    except OSError:
        return False
    if old.lstrip().startswith(SAMPLE_MARK) or FILE.exists():
        return False
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(old, encoding="utf-8")
    LEGACY.write_text(SAMPLE_TEXT, encoding="utf-8")
    return True


SAMPLE_TEXT = open(Path(__file__).with_name("customers_sample.yaml"), encoding="utf-8").read() if Path(__file__).with_name("customers_sample.yaml").exists() else SAMPLE_MARK + " 客先マスタのひな形\ncustomers: []\n"
_LOCK = threading.Lock()
_STRIP = re.compile(r"株式会社|有限会社|合同会社|\(株\)|（株）|\(有\)|㈱|co\.?,?|ltd\.?|inc\.?|corporation|corp\.?|[\s　・,，.。()（）\-－_]", re.I)
MISSING = re.compile(r"客先(名)?\s*(.+?)\s*が客先マスタに無い")


def norm(name: Optional[str]) -> str:
    return _STRIP.sub("", str(name or "")).lower()


def known(path: Optional[Path] = None) -> set:
    path = path or FILE
    try:
        d = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return set()
    out = set()
    for c in d.get("customers") or []:
        for n in [c.get("name"), *(c.get("aliases") or [])]:
            if n:
                out.add(norm(n))
    return out


def _q(s: str) -> str:
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def register(names_and_aliases: dict, path: Optional[Path] = None) -> list:
    """{正式名: {別名,…}} のうちマスタに無い物を末尾に足す。足した名前を返す"""
    path = path or FILE
    with _LOCK:
        have = known(path)
        add = []
        for name, als in names_and_aliases.items():
            if norm(name) in have or not norm(name):
                continue
            have.add(norm(name))
            add.append((name, sorted(a for a in als if a and a != name)))
        if not add:
            return []
        now = datetime.now().isoformat(timespec="seconds")
        txt = path.read_text(encoding="utf-8") if path.exists() else "customers:\n"
        if not txt.endswith("\n"):
            txt += "\n"
        for name, als in add:
            txt += f"  - name: {_q(name)}\n"
            if als:
                txt += f"    aliases: [{', '.join(_q(a) for a in als)}]\n"
            txt += f"    auto: {_q(now)}     # 見積アプリが図面から自動登録(要確認: 正式名・別名を直してよい)\n"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(txt, encoding="utf-8")
        yaml.safe_load(tmp.read_text(encoding="utf-8"))      # 壊れた YAML にしない
        tmp.replace(path)
        fresh.forget(path)
        return [n for n, _ in add]


def own_names() -> set:
    """自社(db/company.yaml の company_name)。自社の見積書などに書かれた自社名は客先として登録しない"""
    try:
        from . import company
        d = company.load()
    except (OSError, yaml.YAMLError):
        return set()
    full = str(d.get("company_name") or "")
    return {norm(x) for x in (full, full.split()[0] if full.split() else "") if norm(x)}


def scan_and_register(records) -> dict:
    """records = (path, rec) の並び(解析済みの図面)。マスタに無い客先を登録し、AIが書いた「マスタに無い」の要確認を片付ける。
    戻り値: {"added": [...], "fixed": [(path, rec), …](保存が要る図面)}"""
    want: dict = {}
    own = own_names()
    for _, rec in records:
        c = ((rec.get("header") or {}).get("customer") or "").strip()
        if c and not any(o and (o in norm(c) or norm(c) in o) for o in own):
            want.setdefault(c, set())
            for r in (rec.get("quality") or {}).get("review_reasons") or []:
                m = MISSING.search(str(r))
                if m and m.group(2).strip() != c:
                    want[c].add(m.group(2).strip())       # AIが書いた短い呼び名は別名に
    added = register(want)
    have = known()
    fixed = []
    now = datetime.now().isoformat(timespec="seconds")
    for p, rec in records:
        q = rec.get("quality") or {}
        rs = q.get("review_reasons") or []
        cust = norm((rec.get("header") or {}).get("customer"))
        drop = []
        for r in rs:
            m = MISSING.search(str(r))
            if m and (norm(m.group(2)) in have or (cust and cust in have)):
                drop.append(r)
        if drop:
            q["review_reasons"] = [r for r in rs if r not in drop]
            q.setdefault("resolved_reasons", []).extend({"reason": r, "at": now, "by": "app", "note": "客先マスタに自動登録"} for r in drop)
            if q.get("status") == "NEEDS_REVIEW" and not q["review_reasons"]:
                q["status"] = "OK"
            fixed.append((p, rec))
    return {"added": added, "fixed": fixed}


_CANON: dict = {"mt": None, "map": {}}


def canonical(name: Optional[str]) -> Optional[str]:
    """客先の表記ゆれを1つの名前にそろえる(2026-11-11 ユーザー指示: 客先P株式会社 / 客先P / 客先P / 客先P … → 客先P株式会社)。
    customers.yaml の name・aliases に(記号・株式会社などを除いて)完全一致したら、その name を返す。無ければそのまま。
    図面の JSON(header.customer)は書き換えない(人の訂正の記録とぶつからないように)。一覧・絞り込み・補正値で使う"""
    if not name:
        return name
    mt = fresh.mtime_ns(FILE)
    if mt is None:
        return name
    if _CANON["mt"] != mt:
        m = {}
        try:
            d = yaml.safe_load(FILE.read_text(encoding="utf-8")) or {}
            for c in d.get("customers") or []:
                for n in [c.get("name"), *(c.get("aliases") or [])]:
                    if n and norm(n) and norm(n) not in m:
                        m[norm(n)] = c.get("name")
        except (OSError, yaml.YAMLError):
            pass
        _CANON.update(mt=mt, map=m)
    return _CANON["map"].get(norm(name)) or name


# 一覧などで客先名から外す会社の種類・敬称(2026-11-11 ユーザー指示: 株式会社・CO.,LTD・CORPORATION を省略。その他はおすすめで追加)
_SHORT = [
    r"株式会社|有限会社|合同会社|合資会社|合名会社|一般社団法人|一般財団法人",
    r"[(（]\s*[株有]\s*[)）]|㈱|㈲",
    r"(?<![A-Za-z])(?:co\s*\.?\s*,?\s*ltd\.?|company\s+limited|corporation|corp\.?|incorporated|inc\.?|limited|ltd\.?|llc|k\s*\.\s*k\s*\.?|co\.)(?![A-Za-z])",
    r"\s*(?:御中|殿|様)$",
]
_SHORT_RE = re.compile("|".join(_SHORT), re.I)


def short(name: Optional[str]) -> Optional[str]:
    """客先名の表示用の短い名前(株式会社・(株)・CO.,LTD・CORPORATION・Inc. などと 御中・殿・様 を外す)。外した結果が空なら元のまま"""
    if not name:
        return name
    t = _SHORT_RE.sub(" ", str(name))
    t = re.sub(r"[\s　]+", " ", t).strip(" ,.、・-　")
    return t or name


def display(name: Optional[str], user: bool = False) -> Optional[str]:
    """一覧に出す客先名: AIの読み取りは表記ゆれをそろえてから短く、人の入力はそろえずに短くだけ"""
    return short(name if user else canonical(name))


migrate()
