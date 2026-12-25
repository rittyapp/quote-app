"""客先マスタ(db/customers.yaml。GitHub に入らない本物の客先。config/customers.yaml は架空のひな形)の自動登録(ユーザー指示 2026-10-23)。

読み取りAIが図面の客先(header.customer)を書いた後、マスタに無い客先をアプリが見つけたら、その場でマスタの末尾に足す。
- 足すだけ(追記)。既にある行・コメントは変えない。足した行には `auto: <日時>` と「要確認」の印を付ける。
- 名前・別名(aliases)のどれかに、記号や「株式会社」などを除いて一致すれば「ある」とみなす。
- 図面の「要確認」に AI が書いた「客先〇〇が客先マスタに無い」は、登録したら確認済みに移す(理由は quality.resolved_reasons に残す)。
"""
from __future__ import annotations

import json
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


# ---------------------------------------------------------------- 客先の決め方(2026-12-25 ユーザー指示)
# 解析AIは読んだ事実だけを書く(customer = FAX などの会社名 / fax_from = FAXの端の会社名 / drawing_owner = 図枠の会社名)。お客様・仕入先の振り分けは、設定に合わせてアプリがする。
# 会社によって「FAXを送って来た会社がお客様」とは限らないので、設定(db/customer_rule.json。設定 → 客先)で切り替える。会社の名前が入るので配布物には入れない
RULE_FILE = DATA / "db" / "customer_rule.json"
RULE_DEFAULT = {"first": "fax", "other": "empty", "companies": {}}
FIRST = {"fax": "FAXの会社名", "frame": "図枠の会社名"}
OTHER = {"empty": "空欄にする(人が入れる)", "frame": "図枠の会社名を入れる", "keep": "そのまま客先に入れる"}
SINCE = "2026-12-25T13:00:00"    # この時刻より後に取り込んだ図面だけ(前からある図面は、人が直しているので変えない)
_OWNER = re.compile(r"[(（]\s*(?:図面元?|図面の持ち主|表題欄)\s*[:：]\s*(.+?)\s*[)）]\s*$")
_ASK = "客先が分からない"


def rule() -> dict:
    try:
        d = json.loads(RULE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    d = d if isinstance(d, dict) else {}
    return {"first": d.get("first") if d.get("first") in FIRST else "fax", "other": d.get("other") if d.get("other") in OTHER else "empty",
            "companies": {k: v for k, v in (d.get("companies") or {}).items() if v in ("customer", "supplier")}}


def rule_save(b: dict) -> dict:
    """設定 → 客先 からの保存。companies は変えた会社だけ({会社名: customer / supplier / ""(自動)})"""
    with _LOCK:
        d = rule()
        for k, ok in (("first", FIRST), ("other", OTHER)):
            if b.get(k) is not None:
                if b[k] not in ok:
                    raise ValueError("客先の決め方の値が違います")
                d[k] = b[k]
        for name, v in (b.get("companies") or {}).items():
            if v not in ("", "customer", "supplier"):
                raise ValueError("お客様・仕入先・自動 のどれかを選んでください")
            for k in [k for k in d["companies"] if norm(k) == norm(name)]:
                d["companies"].pop(k)
            if v and norm(name):
                d["companies"][name] = v
        RULE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = RULE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(RULE_FILE)
    return d


def _human_names() -> set:
    """人が客先マスタに書いた客先(自動登録の行は除く)。仕入先でもある会社は、こちらが優先"""
    try:
        d = yaml.safe_load(FILE.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return set()
    return {norm(n) for c in d.get("customers") or [] if not c.get("auto") for n in [c.get("name"), *(c.get("aliases") or [])] if n}


def _supplier_names() -> set:
    """取引先一覧で、仕入先の印(材料・加工・熱処理・表面処理・溶接・組立・購入品・電機・設計・商社)がある会社。「お客様」の印がある会社と、印の無い会社は入れない"""
    from . import buy_quotes as bq
    out = set()
    for v in bq._scope_edits().values():
        fl = v.get("flags") or {}
        if fl.get("customer") or not (any((v.get("scope") or {}).values()) or any(fl.values())):
            continue
        out |= {norm(n) for n in [v.get("name"), *(v.get("aliases") or [])] if len(norm(n)) >= 2}
    return out


def context() -> dict:
    r = rule()
    return {"own": own_names(), "sup": _supplier_names() - _human_names(), "rule": r, "set": {norm(k): v for k, v in r["companies"].items()}}


def split_owner(name) -> tuple:
    """「A(図面: B)」→ (A, B)。前の書き方の客先から、図枠の会社を分ける"""
    m = _OWNER.search(str(name or ""))
    return (_OWNER.sub("", str(name)).strip() or None, m.group(1)) if m else (str(name or "").strip() or None, None)


def role(name, ctx: dict) -> Optional[str]:
    """own = 自社 / supplier = 仕入先 / None = お客様としてよい。設定で決めた会社が一番強い"""
    n = norm(split_owner(name)[0])
    if not n:
        return None
    if n in ctx["set"]:
        return "supplier" if ctx["set"][n] == "supplier" else None
    if any(o and (o == n or n.startswith(o) or (len(n) >= 3 and o.startswith(n))) for o in ctx["own"]):
        return "own"
    return "supplier" if n in ctx["sup"] else None


def _reasons(rec: dict, add: str = "") -> None:
    q = rec.setdefault("quality", {})
    q["review_reasons"] = [x for x in q.get("review_reasons") or [] if not str(x).startswith(_ASK)] + ([add] if add else [])


def undo_fix(rec: dict, user: bool = False) -> bool:
    """2026-12-25 の朝に自動で直した客先を元に戻す(ユーザー指示: 前からある図面は手で直しているので、直さなくてよい)。そのあと人が入れた客先は変えない"""
    fx = rec.get("customer_fix")
    if not isinstance(fx, dict) or fx.get("undone"):
        return False
    h = rec.setdefault("header", {})
    if not user and h.get("customer") == fx.get("to"):
        h["customer"] = fx.get("from")
    if fx.get("why") == "図面の表題欄" and not h.get("drawing_owner"):
        h["drawing_owner"] = fx.get("to")
    h.pop("supplier", None)
    _reasons(rec)
    fx["undone"] = datetime.now().isoformat(timespec="seconds")
    return True


def decide(rec: dict, ctx: dict, user: bool = False) -> bool:
    """設定に合わせて客先を決める。変えた時だけ True。人が入れた客先・前からある図面は変えない。
    読んだ値は customer_rule.read に残すので、設定を変えれば解析し直さずに決め直せる"""
    if user or str((rec.get("provenance") or {}).get("input_at") or "")[:19] < SINCE or rec.get("page_kind") not in (None, "drawing", "assembly_drawing"):
        return False
    h, prev = rec.get("header") or {}, rec.get("customer_rule") or {}
    cur = h.get("customer") or None
    raw = prev.get("read") if prev and cur == prev.get("set") else cur          # アプリが決めた値のままなら、読んだ値から決め直す
    read, inner = split_owner(raw)
    fax, owner = h.get("fax_from") or None, h.get("drawing_owner") or inner
    if ctx["rule"]["first"] == "frame":
        cands = [owner, read, fax]
    else:
        cands = [None if fax and norm(read) == norm(owner) else read, fax]
    cands = [c for c in cands if c and norm(c)]
    if not cands:
        return False
    new = next((c for c in cands if not role(c, ctx)), None)
    other, kind = ctx["rule"]["other"], role(cands[0], ctx)
    if new is None:
        new = cands[0] if other == "keep" else owner if other == "frame" and owner and not role(owner, ctx) else None
    new = canonical(new) if new else None
    sup = next((c for c in (fax, read) if c and role(c, ctx) == "supplier"), None)
    if new == cur and (not prev or prev.get("supplier") == sup):
        return False
    if inner and not h.get("drawing_owner"):
        h["drawing_owner"] = inner
    h["customer"] = new
    rec["customer_rule"] = {"read": raw, "set": new, "at": datetime.now().isoformat(timespec="seconds"), **({"supplier": sup} if sup else {})}
    _reasons(rec, "" if new else f"{_ASK}(送り元は{'仕入先' if kind == 'supplier' else '自社'}「{cands[0]}」)。客先を入れてください(設定 → 客先 で、この会社をお客様にもできます)")
    return True


def rule_view(rows) -> dict:
    """設定 → 客先 の画面用: 今の決め方と、図面に出てきた会社ごとの お客様/仕入先 の判定。rows = 一覧の行"""
    ctx, cnt, name = context(), {}, {}
    for r in rows:
        for n in {split_owner(r.get("customer_raw"))[0], r.get("fax_from")} - {None, ""}:
            k = norm(n)
            if k:
                cnt[k] = cnt.get(k, 0) + 1
                name.setdefault(k, n)
    for n in ctx["rule"]["companies"]:
        name[norm(n)] = n
    auto = {**ctx, "set": {}}
    out = [{"name": n, "n": cnt.get(k, 0), "auto": role(n, auto) or "customer", "set": ctx["set"].get(k, "")} for k, n in name.items()]
    return {"first": ctx["rule"]["first"], "other": ctx["rule"]["other"], "companies": sorted(out, key=lambda x: (-x["n"], x["name"])), "since": SINCE}


def scan_and_register(records) -> dict:
    """records = (path, rec) の並び(解析済みの図面)。マスタに無い客先を登録し、AIが書いた「マスタに無い」の要確認を片付ける。
    戻り値: {"added": [...], "fixed": [(path, rec), …](保存が要る図面)}"""
    want: dict = {}
    own = own_names()
    for _, rec in records:
        c = split_owner((rec.get("header") or {}).get("customer"))[0] or ""       # 「A(図面: B)」は A だけ登録する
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
