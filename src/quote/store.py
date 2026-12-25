"""図面JSONの読み書き・一覧・再計算・移動(アプリと run.py の共通部品)。"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
from datetime import datetime
import time
from pathlib import Path
from typing import Iterable, Optional

from . import ai_names
from .estimate import CALC_REV, Estimator
from .paths import ARCHIVE, CACHE, DONE, WORK


def iter_json(scope: str = "work") -> Iterable[Path]:
    from . import page_index
    if page_index.on():                    # 見積アプリの中: 控えから(【3】の全フォルダを毎回開かない。2026-12-22)
        return page_index.paths(scope)
    if scope == "all":                     # 一覧は【2】と【3】の両方を見る(ユーザー指示 2026-10-23)
        return sorted(list(WORK.glob("*/*_p*.json")) + list(DONE.glob("*/*_p*.json")))
    base = {"work": WORK, "done": DONE}[scope]
    return sorted(base.glob("*/*_p*.json"))


def _retry(fn, tries: int = 5, wait: float = 0.4):
    """NAS・OneDrive では、同期中や別のAIが書いている瞬間にファイルが一時的に開けない(PermissionError)ことがある → 少し待って再試行。"""
    import time
    for i in range(tries):
        try:
            return fn()
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(wait * (i + 1))


def here(p: Path) -> Path:
    """そのページの今の場所。見回り(sweep)が【2】⇔【3】へ移した直後でも、移った先を返す(2026-11-11 FileNotFoundError 対策)。
    白銅の見積など、読んでから書くまでに数秒かかる処理の途中で移されても、移った先を読み書きする(古い場所に作り直さない)"""
    if p.exists() or not (WORK in p.parents or DONE in p.parents):
        return p
    other = (DONE if WORK in p.parents else WORK) / p.parent.name / p.name
    return other if other.exists() else p


def _load_exact(p: Path) -> dict:
    """その場所のファイルだけを読む(移った先は見ない)"""
    return _retry(lambda: json.loads(p.read_text(encoding="utf-8-sig")))


def load(p: Path) -> dict:
    try:
        from . import page_index
        t = _retry(lambda: p.read_text(encoding="utf-8-sig"))
        rec = json.loads(t)
        page_index.seen(p, t)              # 控えと違っていたら、一覧も直す(外から上書きされた時)
        return rec
    except FileNotFoundError:
        q = here(p)
        if q == p:
            raise
        return _retry(lambda: json.loads(q.read_text(encoding="utf-8-sig")))


def load_many(paths, follow: bool = False, cached: bool = False) -> list:
    """一覧用: 読めないファイルは飛ばして続ける(1つのロックで一覧全体が出なくならないように)。[(path, rec)]
    cached=True: 見積アプリの控えから読む(速い。読むだけの処理用)。直して保存する時は、保存の前に load() で正本を読み直すこと(2026-12-22)
    follow=True(一覧): 読む直前に見回りで【2】⇔【3】へ移っていたら、移った先から読む(2026-10-27 「読めない」の表示の件)。"""
    out, seen = [], set()
    from . import page_index
    for p in paths:
        if follow and p.stem in seen:
            continue
        pg = page_index.page(p) if cached else None
        if pg:
            out.append((p, json.loads(pg.text)))
            seen.add(p.stem)
            continue
        try:
            out.append((p, _load_exact(p)))        # 移っていたら下で「移った先の場所」と一緒に返す(前は古い場所のまま返していた。2026-12-22)
            seen.add(p.stem)
        except FileNotFoundError:
            other = (DONE if WORK in p.parents else WORK) / p.parent.name / p.name
            if follow and other.exists():
                try:
                    out.append((other, load(other)))
                    seen.add(p.stem)
                    continue
                except (OSError, ValueError):
                    pass
            if not follow:
                continue                 # 見回り・数え上げ: 移った・消えたページは黙って飛ばす(次の回で数える)
            print(f"読めないので一覧から外しました(移動中か削除): {p}")
        except ValueError as ex:          # 解析AIが書いている途中(JSONが途中まで)。次の表示・見回りで読める
            print(f"書き込み中のため今回は一覧に出せませんでした(次の更新で出ます): {p.name} … {ex}")
        except (PermissionError, OSError) as ex:
            print(f"読めないので一覧から外しました: {p} … {ex}")
    return out


def save(p: Path, rec: dict) -> None:
    if ARCHIVE in p.parents:
        raise PermissionError("archive の図面は変更できません(先に「戻す」で【3】へ戻してください)")
    p = here(p)                   # 読んだ後に【2】⇔【3】へ移っていたら、移った先に書く(古い場所に同じページを作らない)
    if p.exists() and not (rec.get("provenance") or {}).get("processed_at"):
        # 処理日が無いJSON(手で作られた物など)は、上書きで日付が変わらないよう保存前に固定する
        rec.setdefault("provenance", {})["processed_at"] = processed_at(rec, p)
    tmp = p.with_suffix(".json.tmp")
    text = json.dumps(rec, ensure_ascii=False, indent=2) + "\n"
    _retry(lambda: tmp.write_text(text, encoding="utf-8"))
    _retry(lambda: tmp.replace(p))
    from . import page_index
    page_index.saved(p, text)     # 一覧の控えにもその場で反映(NAS を読み直さない)


def keep_mtime(p: Path, st) -> None:
    """ファイルの更新日時を元に戻す(再計算など「データの更新」ではない保存の後)"""
    from . import page_index
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
    page_index.resig(p)


def _moved(*folders) -> None:
    from . import page_index
    for f in folders:
        page_index.touch(f)


def find(rec_id: str) -> Optional[Path]:
    # 速い道(2026-11-20): ページIDから _pNNN を取った名前がフォルダ名。【2】【3】の決まった場所を2回見るだけ。
    # (前は【2】【3】の全ページを並べて探していたので、NAS では図面詳細を開くのに何十秒もかかった)
    rec_id = str(rec_id or "")
    case = re.sub(r"_p\d+$", "", rec_id)
    if case and case != rec_id:
        for base in (WORK, DONE):
            q = base / case / f"{rec_id}.json"
            try:
                if q.is_file():
                    return q
            except OSError:
                pass
    for scope in ("work", "done"):              # 名前の付け方が違う古いページ用(遅い道)
        for p in iter_json(scope):
            if p.stem == rec_id:
                return p
    from . import archive          # 見つからなければ archive(【7】)の中を探す
    return archive.path_of(rec_id)


_LABELS: dict = {}


def _label(kind: str, code):
    if not _LABELS:
        from .normalize import Catalog
        c = Catalog()
        _LABELS["surface"] = {x["code"]: x["label"] for x in c.processes.get("surface_treatments", [])}
        _LABELS["heat"] = {x["code"]: x["label"] for x in c.processes.get("heat_treatments", [])}
    if not code or code == "NONE":
        return ""
    return _LABELS[kind].get(code, code)


def processed_at(rec: dict, path: Path) -> str:
    """データ処理日(=取り込んだ日時)。provenance.processed_at → 無ければページ画像/JSONの更新日時。"""
    v = (rec.get("provenance") or {}).get("processed_at")
    if v:
        return str(v)
    for f in (path.with_suffix(".png"), path.with_suffix(".pdf"), path):
        if f.exists():
            return datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec="seconds")
    return ""


# 一覧の「更新日」(ユーザー指示 2026-10-22: AIの解析が終わって直したデータ・ユーザーが入力したデータの新しい方)
#   ファイルの更新日時は、再計算・移動・コピーでも変わるので使わない。
#   AI の時刻 = extraction.at(日時で書かれていれば)か、読み取った中身(事実)が変わったのをアプリが見つけた時刻(.cache/fact_seen.json)
#   人の時刻 = fact_edits / adjust_history / adjust.decided / actual.entered_at / sourcing の at
# アプリや人が書く項目(要確認の片付け・分類・SKIP 等)は「AIが読み直した」に数えない(2026-10-23 客先の自動登録で更新日が変わった件)
NOT_FACTS = {"material_quote_web", "material_quote_result", "material_quote_history", "material_pick", "material_quotes", "ai_conflicts", "quality", "category", "skip_reason", "reanalyze_history", "estimate", "weights", "pricing", "process_steps", "material_pricing", "provenance", "adjust", "adjust_history",
             "fact_edits", "actual", "quotes", "sourcing", "selected", "techs_input", "techs_input_history", "material_quote_result", "material_quote_history", "check", "preread", "dimcheck"}
_SEEN_FILE = None
_SEEN: Optional[dict] = None


def _seen_path() -> Path:
    from .paths import CACHE
    return CACHE / "fact_seen_v3.json"            # v3: アプリ・人が書く項目を数えない(2026-10-23)。v2 の時刻は引き継ぐ


# v2 → v3 の引き継ぎで捨てる時刻: 2026-10-23 17:30〜17:45 は客先の自動登録で付いた誤った時刻(AIの読み取りではない)
_BAD_V2 = ("2026-10-23T17:30", "2026-10-23T17:45")


def _load_seen(sp: Path) -> dict:
    try:
        return json.loads(sp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    try:                                           # 初めて v3 を使う時: v2 の時刻を引き継ぐ(ハッシュは次に見た時に作り直す)
        v2 = json.loads((sp.parent / "fact_seen_v2.json").read_text(encoding="utf-8"))
        return {k: ["", t] for k, (h, t) in v2.items() if not (_BAD_V2[0] <= t < _BAD_V2[1])}
    except (OSError, ValueError, TypeError):
        return {}


def _facts_hash(rec: dict) -> str:
    import hashlib
    body = {k: v for k, v in rec.items() if k not in NOT_FACTS}
    if isinstance(body.get("extraction"), dict):          # 優先・再解析の印・人の確認はアプリ/人が書く
        ex = {k: v for k, v in body["extraction"].items() if k not in ("priority", "reanalyze", "reviewed_by", "reviewed_at")}
        if "by_before" in ex:                              # 記録の名前だけを直した(2026-12-22)のは「AIが読み直した」に数えない
            ex["by"] = ex["by_before"]
        body["extraction"] = {k: v for k, v in ex.items() if k not in ("by_before", "by_note", "corrections")}
    return hashlib.sha1(json.dumps(body, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


_RUNS: Optional[dict] = None


def _run_end_for(page_id: str, after: str) -> Optional[str]:
    """logs/agent_runs.jsonl から、このページを対象にした図面解析の回の終了時刻(取り込みより後で一番早いもの)。"""
    global _RUNS
    if _RUNS is None:
        _RUNS = {}
        try:
            from .paths import LOGS
            for l in (LOGS / "agent_runs.jsonl").read_text(encoding="utf-8").splitlines():
                d = json.loads(l)
                if d.get("event") != "end" or not d.get("ended_at"):
                    continue
                try:                               # すぐ失敗した回(モデルにつながらない等)は読んでいないので除く
                    dur = (datetime.fromisoformat(d["ended_at"]) - datetime.fromisoformat(d["started_at"])).total_seconds()
                except (KeyError, ValueError):
                    dur = 0
                if d.get("returncode") not in (0,) and dur < 180:
                    continue
                for pid in d.get("pages") or []:
                    _RUNS.setdefault(pid, []).append(d["ended_at"])
        except (OSError, ValueError):
            pass
    ends = sorted(t for t in _RUNS.get(page_id, []) if t >= (after or ""))
    return ends[0] if ends else None


def _page_path(page_id: str) -> Path:
    return WORK / page_id.rsplit("_p", 1)[0] / f"{page_id}.json"


def note_ai_finished(paths: list) -> None:
    """図面解析が終わった時に呼ぶ: 中身が変わったページの「AIの読み取り」時刻を今にする。"""
    global _RUNS
    _RUNS = None
    for p, rec in load_many(paths):
        try:
            _ai_time(rec, p)
        except Exception:  # noqa: BLE001
            pass


_SEEN_HOLD = {"on": False, "need": False}      # 一覧の行をまとめて作る間は書かずに、終わってから1回だけ書く(2026-12-22)


def flush_seen() -> None:
    if _SEEN_HOLD["need"] and _SEEN is not None:
        _SEEN_HOLD["need"] = False
        _save_seen(_seen_path(), now=True)


def _save_seen(sp: Path, now: bool = False) -> None:
    if _SEEN_HOLD["on"] and not now:
        _SEEN_HOLD["need"] = True
        return
    try:
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text(json.dumps(dict(_SEEN), ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _ai_time(rec: dict, path: Path) -> Optional[str]:
    """AI が事実を書いた(直した)時刻。中身が変わったのを最初に見た時刻を覚えておく。"""
    global _SEEN
    ext = rec.get("extraction") or {}
    at = str(ext.get("at") or "")
    if ext.get("status") == "TODO":
        return None
    sp = _seen_path()
    if _SEEN is None:
        _SEEN = _load_seen(sp)
    key, h = rec.get("id") or path.stem, _facts_hash(rec)
    old = _SEEN.get(key)
    now_s = datetime.now().isoformat(timespec="seconds")
    future = len(at) > 10 and at[:19] > now_s       # AIが未来の時刻を書いた(指示書の例を写した等)→ 使わず、見つけた今の時刻にする(2026-10-29)
    if future:
        at = ""
    if old and str(old[1])[:19] > now_s:            # 未来の時刻で覚えてしまったページは、気づいた今の時刻に直す
        _SEEN[key] = [old[0], now_s]
        old = _SEEN[key]
        _save_seen(sp)
    if old and old[0] == "":                      # v2 から引き継いだ時刻: ハッシュだけ今の物にする(時刻は変えない)
        _SEEN[key] = [h, old[1]]
        old = _SEEN[key]                          # 保存は次に何か変わった時にまとめて(NAS への書き込みを減らす)
    if not old or old[0] != h:
        if old:                                   # 中身が変わった = AI が直した。ただし人の訂正(fact_edits)で変わった時は AI の時刻にしない
            last_edit = ((rec.get("fact_edits") or [{}])[-1]).get("at") or ""
            t = old[1] if last_edit > old[1] else datetime.now().isoformat(timespec="seconds")
        else:                                     # 初めて見た: 日時で書いてあればそれ → 無ければ図面解析の実行記録(このページを含む回の終了時刻)
            pa = (rec.get("provenance") or {}).get("processed_at") or ""
            t = now_s if future else (at if len(at) > 10 else (_run_end_for(key, pa) or (f"{at}T00:00:00" if at and not pa.startswith(at) else pa)))
        _SEEN[key] = [h, t]
        _save_seen(sp)
    t = _SEEN[key][1]
    return max(t, at) if len(at) > 10 else t


def updated_at(rec: dict, path: Path) -> tuple[str, str]:
    """一覧の更新日と、その中身(AIの読み取り / 人の訂正 …)。再計算では変わらない。"""
    adj = rec.get("adjust") or {}
    cands = [(processed_at(rec, path), "取り込み"),
             (_ai_time(rec, path), "AIの読み取り"),
             (((rec.get("fact_edits") or [{}])[-1]).get("at"), "人の訂正"),
             (((rec.get("adjust_history") or [{}])[-1]).get("at"), "人の金額調整" if ((rec.get("adjust_history") or [{}])[-1]).get("by") in (None, "", "user") else "AIの金額入力"),
             ((adj.get("decided") or {}).get("at"), "原価・売価の決定"),
             ((rec.get("actual") or {}).get("entered_at"), "実績の入力"),
             ((rec.get("ai_estimate") or {}).get("at"), "AI推定"),
             (max([c.get("at") or "" for c in (rec.get("sourcing") or {}).get("candidates") or []] or [""]), "仕入れ先候補"),
             ((rec.get("techs_input") or {}).get("at"), "テックス入力"),
             ((rec.get("techs_input") or {}).get("edited_at"), "テックス入力済みからの人の訂正")]
    now_s = datetime.now().isoformat(timespec="seconds")      # 未来の時刻(書き間違い)は更新日に使わない(2026-10-29)
    cands = [(str(v)[:19], why) for v, why in cands if v and len(str(v)) >= 10 and str(v)[:2] == "20" and str(v)[:19] <= now_s]
    return max(cands) if cands else ("", "")


def _web_ats(o) -> list:
    """白銅・シンクス・ミスミなどの Web 見積の記録(取れた物も、取れなかった物も)の時刻を全部"""
    if isinstance(o, dict):
        return ([o["at"][:19]] if isinstance(o.get("at"), str) else []) + [t for k, v in o.items() if k != "at" for t in _web_ats(v)]
    return [t for v in o for t in _web_ats(v)] if isinstance(o, list) else []


def tab_times(rec: dict, path: Path) -> dict:
    """図面詳細のタブごとの日時(2026-11-02): 解析日時 / 原価の変更日時 / 材料候補の変更日時。無い物は空"""
    ext = rec.get("extraction") or {}
    ana = None if ext.get("status") in (None, "TODO") else (str(ext.get("at") or "")[:19] or _ai_time(rec, path))
    cost = [str(h.get("at") or "")[:19] for h in rec.get("adjust_history") or [] if h.get("at")]
    mat = [str((v or {}).get("at") or "")[:19] for v in (rec.get("material_pick") or {}).values()]
    for w in (rec.get("material_quote_web") or {}).values():
        mat += [str((it or {}).get("at") or "")[:19] for it in ((w or {}).get("items") or {}).values()]
    mat += [str(h.get("at") or "")[:19] for h in rec.get("adjust_history") or [] if set(h.get("fields") or []) & {"material_source", "material_supplier"}]
    # 解析日時 = 全部終わった時刻: 図面の読み取りと、その後の白銅・シンクスなどの自動入力のうち、一番後(2026-12-25 ユーザー指示)
    now_s = datetime.now().isoformat(timespec="seconds")
    done = max([ana, *[t for t in _web_ats(rec.get("material_quote_web")) if t[:2] == "20" and len(t) >= 16 and t <= now_s]]) if ana else None
    return {"analyzed_at": ana or None, "done_at": done, "cost_at": max(cost) if cost else None, "mat_at": max([m for m in mat if m] or [""]) or None}


def newest_first(rows: list[dict]) -> list[dict]:
    """一覧の既定の並び: 更新日の新しい順(人が直したページが上に来る)。同じ日時の中はPDF・ページ順。"""
    rows = sorted(rows, key=lambda r: (r.get("folder") or "", r.get("id") or ""))            # ページ順(昇順)
    return sorted(rows, key=lambda r: ((r.get("input_at") or r.get("processed_at") or "")[:16], r.get("folder") or ""), reverse=True)


def _reason_list(x) -> list:
    """要確認の理由を文字の一覧にそろえる。AIが入れ子の一覧・文字1つ・辞書で書いても一覧が壊れないように(2026-10-29)。"""
    if x is None or x == "":
        return []
    if isinstance(x, (list, tuple)):
        out = []
        for v in x:
            out += _reason_list(v)
        return out
    if isinstance(x, dict):
        return [json.dumps(x, ensure_ascii=False)]
    return [str(x)]


def _bars(m: dict):
    """在庫の丸棒を使う図面: [{key: "S45C|20", dia, len(1個), qty, per_bar, bars, bar_mm, need_mm}]。使わない図面は None"""
    from .stock import key
    return [{"key": f"{s['grade']}|{key(s['dia'])}", **{k: s.get(k) for k in ("grade", "dia", "len", "qty", "per_bar", "bars", "bar_mm", "need_mm")}}
            for s in ([m["stock"]] if m.get("stock") else [p["stock"] for p in m.get("parts") or [] if isinstance(p, dict) and p.get("stock")]) if s.get("grade")] or None


def _mat_source(m: dict) -> str:
    """材料費の元。古い計算結果(source が無い)でも、使っている値から判断する(2026-10-29)"""
    if m.get("source"):
        return m["source"]
    if m.get("quoted"):
        return (m["quoted"] or {}).get("supplier_label") or "白銅"
    return "人" if m.get("override") else "解析"


def _can_undo_todo(rec: dict) -> bool:
    """間違って TODO に戻した解析済み(前の解析結果が残っている)か"""
    ext = rec.get("extraction") or {}
    if ext.get("status") != "TODO":
        return False
    hs = (rec.get("reanalyze_history") or []) + [ext.get("reanalyze") or {}]
    return any(h.get("from_status") not in (None, "TODO") for h in hs)


def _canon_customer(c, user: bool = False):
    """一覧・絞り込み用の客先名(2026-11-11): AIの読み取りは customers.yaml の別名でそろえ、株式会社・CO.,LTD などを外す。人の入力はそろえず外すだけ"""
    try:
        from .customers import display
        return display(c, user)
    except Exception:  # noqa: BLE001
        return c


def _user_customer(rec: dict) -> bool:
    """客先を人が入力した図面か(人の入力はそろえずにそのまま出す。2026-11-11 ユーザー指示)"""
    cur = (rec.get("header") or {}).get("customer")
    return any(e.get("field") == "customer" and e.get("by") not in ("auto", "app", "ai") and e.get("new") == cur
               for e in rec.get("fact_edits") or [])


def _g(x) -> str:
    """寸法の表示。None・文字などの読み取り値でも一覧が止まらないように(2026-11-20)"""
    try:
        return f"{float(x):g}"
    except (TypeError, ValueError):
        return "?" if x in (None, "") else str(x)


def _preread_view(rec: dict) -> dict:
    if not rec.get("preread"):
        return {}
    try:
        from .preread import view
        return view(rec)
    except Exception:  # noqa: BLE001
        return {}


def _dimcheck_view(rec: dict):
    if not rec.get("dimcheck"):
        return None
    try:
        from .dimcheck import view
        return view(rec)
    except Exception:  # noqa: BLE001
        return None


def _sup_prices(rec: dict) -> dict:
    """材料屋ごとの価格(1個) {hakudo: {yen, delivery} か {note: 取れなかった理由}, shinx: {...}, misumi: {...}}。無い材料屋は入れない"""
    out = {}
    web = rec.get("material_quote_web") or {}
    if rec.get("materials"):                       # 材料が2つ以上: 後から入った見積番号も出す(片方だけ取れた時も。2026-12-24)
        from .quote_no import refresh
        refresh(rec)
    for o in ((rec.get("estimate") or {}).get("material") or {}).get("quote_options") or []:
        if o.get("supplier"):
            out[o["supplier"]] = {k: o.get(k) for k in ("yen", "delivery", "spec", "web_no", "got", "of", "stale", "qty") if o.get(k) not in (None, "")}
    from . import multi
    if multi.parts(rec):                             # 材料が2つ以上: 合計(全部そろっていない時は 1/2 のように出す)
        pr = multi.prices(rec)
        for s in multi.COND:                         # 1つも値段が無く、これから取る物も無い時だけ「取れず」
            xs = [r["sup"][s] for r in pr]
            if s not in out and not any(x.get("wait") for x in xs):
                out[s] = {"note": " / ".join(dict.fromkeys(str(x.get("why")) for x in xs if x.get("why"))) or "取れず"}
        return out
    w = web.get("shinx") or {}
    it = (w.get("items") or {}).get(w.get("confirmed") or "") or {}
    if it.get("ok"):
        out["shinx"] = {"yen": it.get("unit_price"), "delivery": it.get("delivery"), "spec": it.get("spec"), "qty": it.get("qty"), "web_no": it.get("web_no"), "no_at": it.get("at"), **({"stale": True} if (out.get("shinx") or {}).get("stale") else {})}
    for s in ("hakudo", "shinx"):
        fl = (web.get(s) or {}).get("auto_fail") or {}
        if s not in out and fl:
            out[s] = {"note": fl.get("brief") or "取れず"}
    return out


def _auto_contact(customer):
    """担当が空の図面に出す「その客先で最後に使った担当」(2026-12-20 ユーザー指示。見積書出力でもこれが入る)"""
    try:
        from . import quote_sheet
        return quote_sheet.last_contact(customer)
    except Exception:  # noqa: BLE001
        return None


def _same_key(rec: dict, path: Path):
    """同じ名前・同じ中身の PDF の同じページか(別のサーバーのフォルダをまとめた時などに、一覧で新しい方だけ出すための印。2026-12-23)"""
    s = rec.get("source") or {}
    if not s.get("sha256"):
        return None
    base = (rec.get("provenance") or {}).get("base_name") or path.parent.name
    return hashlib.sha1(f"{base}|{s.get('page')}|{s['sha256']}".encode("utf-8")).hexdigest()[:12]


def summary(rec: dict, path: Path) -> dict:
    h, e = rec.get("header") or {}, rec.get("estimate") or {}
    dims = rec.get("dimensions") or {}
    size = (f"φ{_g(dims.get('diameter_mm'))}×{_g(dims.get('length_mm'))}" if dims.get("diameter_mm") and dims.get("length_mm")
            else "×".join(_g(x) for x in dims.get("finished_sizes") or []))
    q = rec.get("quality") or {}
    reasons = list(dict.fromkeys(_reason_list(e.get("reasons")) + _reason_list(q.get("review_reasons"))
                                 + ["検査: " + str(x) for x in ((rec.get("check") or {}).get("errors") or []) if "TODO" not in str(x)]))
    return {
        "id": rec["id"], "folder": path.parent.name, "same": _same_key(rec, path),
        "category": rec.get("category") if rec.get("category") is not None else (rec.get("provenance") or {}).get("case_folder"), "page_kind": rec.get("page_kind"), "quote_target": rec.get("quote_target"),
        "customer": _canon_customer(h.get("customer"), _user_customer(rec)), "customer_raw": h.get("customer"), "frame_co": h.get("drawing_owner") or __import__("quote.customers", fromlist=["x"]).split_owner(h.get("customer"))[1], "fax_from": h.get("fax_from"), "sent_supplier": (rec.get("customer_rule") or {}).get("supplier"), "contact": h.get("contact"), "contact_auto": (None if h.get("contact") else _auto_contact(_canon_customer(h.get("customer"), _user_customer(rec)))), "customer_dept": h.get("customer_dept"), "drawing_no": h.get("drawing_no"), "part_name": h.get("part_name"),
        "buy_src": (rec.get("provenance") or {}).get("buy_src"),             # 仕入先の資料から入れた図面 = 「仕入図」の印(2026-12-24)
        "pre": _preread_view(rec) or None,                                   # 下読み(アプリの OCR)の図番・材質(2026-12-18)
        "reuse": None if (rec.get("reuse") or {}).get("mark_off") or (rec.get("reuse") or {}).get("from") == rec["id"] else rec.get("reuse") or None, "reuse_wait": (rec.get("extraction") or {}).get("reuse_wait"),     # 同じ図面の流用(2026-11-20)
        "ai_by": ai_names.code((rec.get("extraction") or {}).get("by")) or None, "guide_rev": (rec.get("extraction") or {}).get("guide_rev"),   # 検索の裏コマンド by: / rev: 用(2026-11-20)
        "grade": (rec.get("material") or {}).get("grade"), "supply_code": (rec.get("material") or {}).get("supply_code"),
        "surface": _label("surface", (rec.get("surface") or {}).get("code")),
        "heat": _label("heat", (rec.get("heat_treatment") or {}).get("code")),
        "materials": [{"name": p.get("name"), "grade": p.get("grade"), "size": __import__("quote.multi", fromlist=["x"]).size_text(p), "qty": p.get("qty") or 1} for p in __import__("quote.multi", fromlist=["x"]).parts(rec)] or None,   # 材料が2つ以上(2026-12-24)
        "partial": e.get("partial") if ((rec.get("adjust") or {}).get("partial") or {}).get("on") else None, "loss": e.get("loss") or (max(0, (e.get("cost_per_piece") or 0) - e["unit_price"]) if e.get("unit_price") else 0),      # 部分見積もり・原価割れ(2026-12-25)
        "size": size, "process": e.get("process_label") or rec.get("process_main"), "precision": rec.get("precision_class"),
        "qty": e.get("qty") or h.get("quantity"),
        "material_yen": (e.get("material") or {}).get("yen_per_piece"),
        "mat_quote": (e.get("material") or {}).get("quoted"),     # 材料屋の回答の単価を材料費に使っている時(2026-10-29)
        "mat_quote_avail": (e.get("material") or {}).get("quote_available") or (e.get("material") or {}).get("quoted"),
        "mat_quote_opts": [{"supplier": o.get("supplier"), "label": o.get("supplier_label"), "yen": o.get("yen"), **({"got": o["got"], "of": o["of"]} if o.get("of") else {})}
                           for o in ((e.get("material") or {}).get("quote_options") or [])],   # 取れている材料屋・購入品の価格(一覧のアイコン。2026-11-11)   # 材料屋の回答がある(使っていなくても)
        "sup": _sup_prices(rec),                                              # 白銅・シンクス・ミスミの価格の列(2026-12-22)
        "dimq": _dimcheck_view(rec),                                          # 図面の数字に見つからない外形寸法(2026-12-22)
        "mat_used": (e.get("material") or {}).get("used"), "mat_picked": (e.get("material") or {}).get("picked"),      # 材料費に使っている材料屋・自動か人か(一覧の色。2026-12-24)
        "mat_parts": [{"name": x.get("name"), "by": x.get("by"), "yen": None if x.get("yen") is None else x["yen"] * int(x.get("qty") or 1)} for x in (e.get("material") or {}).get("parts") or []] or None,      # 材料が2つ以上: どの材料がどこの値段か
        "matq_qty": __import__("quote.qty_requote", fromlist=["x"]).view(rec),      # 数量を変えた後の、材料屋の値段の数量(2026-12-24)
        "bars": _bars(e.get("material") or {}),                               # 在庫の丸棒: 何本要るか(材料モードの右端。2026-12-25)
        "mat_calc": (e.get("material") or {}).get("calc_yen_per_piece"),       # 解析結果(計算)の材料費
        "mat_source": _mat_source(e.get("material") or {}),                   # 今の材料費の元: 人 / 白銅 / 解析
        "mat_detail": {k: (e.get("material") or {}).get(k) for k in ("grade", "supply_code", "stock_dims_mm", "stock_kg", "base_yen_per_kg", "mill_fee", "cut_fee")},
        "matq_sent": ((rec.get("material_quotes") or [{}])[-1]).get("at") if rec.get("material_quotes") else None,   # 「材料見積準備」でCSVを作った日時
        "machining_yen": (e.get("machining") or {}).get("yen_per_piece"),
        "outsourcing_yen": (e.get("outsourcing") or {}).get("yen_per_piece"), "cost": e.get("cost_per_piece"),
        "unit_price": e.get("unit_price"), "amount": e.get("amount"), "tiers": e.get("tiers"),
        "status": e.get("status") or q.get("status"), "reasons": reasons,
        "extraction": (rec.get("extraction") or {}).get("status"), "drawing_factor": (rec.get("adjust") or {}).get("drawing_factor", 1.0),
        "override": (rec.get("adjust") or {}).get("override_unit_price"), "remark": (rec.get("adjust") or {}).get("remark"),
        "note": (rec.get("adjust") or {}).get("note"), "actual": rec.get("actual"),
        "png": f"{path.parent.name}/{path.stem}.png", "pdf": f"{path.parent.name}/{path.stem}.pdf",
        "scope": "done" if DONE in path.parents else "work", "quotes": rec.get("quotes", []), "quoted": bool(rec.get("quotes")), "priority": (rec.get("extraction") or {}).get("priority"), "can_undo_todo": _can_undo_todo(rec),
        "processed_at": processed_at(rec, path), "computed_at": e.get("computed_at"),
        "input_pc": (rec.get("provenance") or {}).get("input_pc"),
        "input_at": (rec.get("provenance") or {}).get("input_at") or processed_at(rec, path),   # 一覧の入力日時(2026-11-02。古いデータは取り込み日時)
        **tab_times(rec, path),
        "edited_at": ((rec.get("fact_edits") or [{}])[-1]).get("at"), "n_edits": len(rec.get("fact_edits") or []),
        "pre_edits": sum(1 for x in rec.get("fact_edits") or [] if x.get("phase") == "before_ai"),
        "conflicts": len(rec.get("ai_conflicts") or {}),
        "techs_at": (rec.get("techs_input") or {}).get("at"),                 # テックスに自動入力した日時(2026-10-29)
        "techs_edited_at": (rec.get("techs_input") or {}).get("edited_at"),   # その後に人が直した日時
        **_decided_and_buy(rec),
        "user_inputs": __import__("quote.list_edit", fromlist=["flags"]).flags(rec),   # 一覧の色付け(2026-10-23)
        **dict(zip(("updated_at", "updated_by"), updated_at(rec, path))),
    }


def _decided_and_buy(rec: dict) -> dict:
    """タイル・一覧用: 人が決めた原価・売価と、実績(過去の買値)・仕入れ先候補。"""
    adj = rec.get("adjust") or {}
    dec = {} if (adj.get("partial") or {}).get("on") else adj.get("decided") or {}      # 部分見積もり中は、全体に決めた値を出さない(2026-12-25)
    a = rec.get("actual") or {}
    buy = a.get("buy") or {}
    lines = buy.get("lines") or []
    buy_total = sum((l.get("amount") or 0) for l in lines if l.get("per") in (None, "", "個")) if lines else None
    ai = rec.get("ai_estimate") or {}
    cands = (rec.get("sourcing") or {}).get("candidates") or []
    # 実績(ユーザー 2026-10-22: 実績原価・実績売価を入れ、粗利率・見積精度を見る。見積と実績をはっきり分ける)
    a_cost = a.get("cost_unit") or (buy_total or None)
    a_sell = (a.get("sell") or {}).get("unit_price") or a.get("unit_price")
    e = rec.get("estimate") or {}
    return {"actual_cost": a_cost, "actual_sell": a_sell,
            "actual_margin": round((a_sell - a_cost) / a_sell, 3) if a_cost and a_sell else None,
            "acc_cost": round(e["cost_per_piece"] / a_cost, 3) if a_cost and e.get("cost_per_piece") else None,
            "acc_sell": round(e["unit_price"] / a_sell, 3) if a_sell and e.get("unit_price") else None,
            "decided_cost": dec.get("cost"), "decided_price": dec.get("unit_price"),
            "buy_actual": buy_total or None,
            "buy_supplier": buy.get("supplier") or next((l.get("supplier") for l in lines if l.get("supplier")), None),
            "buy_date": buy.get("date"),
            "supplier_candidate": (cands[0].get("supplier") if cands else None)
                                  or next((c.get("supplier") for c in ai.get("supplier_candidates") or []), None),
            "supplier_by_ai": not cands and bool(ai.get("supplier_candidates")),
            "ai_buy_price": (ai.get("buy_price") or {}).get("unit_price"),
            "has_adjust": bool(adj.get("rule_overrides") or adj.get("minutes") or adj.get("material_yen") not in (None, ""))}


def run_check(rec: dict, est=None) -> list:
    """図面JSONの書き方の検査(validate.py = run.py check と同じ)。結果を rec["check"] に残す。
    読むだけの検査なので、AIのトークンは使わない。アプリの「再計算」と、解析が終わった時の再計算で必ず通る(2026-10-29)"""
    from .validate import validate
    try:
        errs = validate(rec, getattr(est, "cat", None))
    except Exception as ex:  # noqa: BLE001
        errs = [f"検査できませんでした: {type(ex).__name__}: {ex}"]
    rec["check"] = {"at": datetime.now().isoformat(timespec="seconds"), "errors": errs}
    ext = rec.get("extraction") or {}                    # AIが書いた「run.py check は未実行」は、検査したので消す
    notes = ext.get("notes")
    if isinstance(notes, list):
        ext["notes"] = [n2 for n2 in notes if not (isinstance(n2, str) and "run.py check" in n2 and "未実行" in n2)]
    elif isinstance(notes, str) and "run.py check" in notes and "未実行" in notes:
        ext["notes"] = notes.replace("run.py check は未実行", "").strip(" 。、") or None
    return errs


PRICE_CONFIGS = ("estimate_rules.yaml", "corrections.yaml", "materials.yaml", "processes.yaml", "supply_forms.yaml",
                 "material_pricing.yaml", "machining_times.yaml", "market_processes.yaml", "process_times.yaml")


def _price_config_mtime() -> str:
    from .paths import CONFIG
    ts = [(CONFIG / n).stat().st_mtime for n in PRICE_CONFIGS if (CONFIG / n).exists()]
    from . import stock
    if stock.FILE.exists():
        ts.append(stock.FILE.stat().st_mtime)
    return datetime.fromtimestamp(max(ts)).isoformat(timespec="seconds") if ts else ""


def maintain(est=None, limit: int = 300) -> dict:
    """必要な図面だけ、再計算と書き方の検査をする。アプリが数分ごとに呼ぶ(2026-10-29 ユーザー指示「必要なのをアプリが検知して定期実行」)
      再計算する: 計算結果が無い / 価格の設定(config の yaml)が計算の後に変わった / 計算の後に図面のJSONが書き換えられた(AI・人) / 計算ルールの版が違う
      検査だけ:   検査していない / 検査の後に書き換えられた
    「再計算」ボタンは今までどおり全部を計算し直す"""
    est = est or Estimator()
    cfg_t = _price_config_mtime()
    rv = (getattr(est, "rules", None) or {}).get("rule_version")
    calc_n = check_n = 0
    changes = []
    from . import page_index, price_lock, reuse
    for p, rec in load_many(iter_json("all"), cached=True):
        if (rec.get("extraction") or {}).get("status") == "TODO":
            continue
        try:
            mt0 = page_index.mtime(p)
        except OSError:
            continue
        mt = datetime.fromtimestamp(mt0 - 5).isoformat(timespec="seconds")   # 保存と計算の時刻のずれ(数秒)は見ない
        e = rec.get("estimate") or {}
        ca = str(e.get("computed_at") or "")
        need_calc = (not e or not ca or (cfg_t and ca < cfg_t) or ca < mt or (rv and e.get("rule_version") not in (None, rv))
                     or (e.get("status") != "SKIP" and e.get("calc_rev") != CALC_REV) or reuse.broken(rec))
        if need_calc and price_lock.frozen(rec):     # ロック中(見積書を出した図面など)は、全体の値が変わっても計算し直さない(2026-12-22)
            need_calc = False
        ck = (rec.get("check") or {}).get("at") or ""
        need_check = need_calc or not ck or ck < mt
        if not need_check:
            continue
        try:
            st = p.stat()
            rec = load(p)                   # 直して保存するので、控えではなく正本から
            if (rec.get("extraction") or {}).get("status") == "TODO":
                continue
            run_check(rec, est)
            if need_calc:
                old_u = e.get("unit_price")
                rec = est.apply(rec)
                calc_n += 1
                new_u = (rec.get("estimate") or {}).get("unit_price")
                if old_u != new_u and len(changes) < 30:       # 値が変わった図面(コンソールに出す。2026-10-30)
                    changes.append({"drawing_no": (rec.get("header") or {}).get("drawing_no") or p.stem, "old": old_u, "new": new_u})
            else:
                check_n += 1
            save(p, rec)
            keep_mtime(p, st)     # 再計算・検査は「データの更新」ではない(一覧の更新日を変えない)
        except FileNotFoundError:
            pass                            # 計算中に【2】→【3】へ移った(見回り)だけ。次の回に移った先で計算する(2026-12-11 赤字を出さない)
        except Exception as ex:  # noqa: BLE001
            print(f"自動の再計算・検査ができませんでした: {p.name} … {type(ex).__name__}: {ex}")
        if calc_n + check_n >= limit:
            break
    if calc_n < limit:                      # archive(【7】)の計算が古い物も(索引で判断。ファイルは開かない)
        try:
            from . import archive
            calc_n += archive.recalc(est, limit=limit - calc_n)
        except Exception as ex:  # noqa: BLE001
            print(f"archive の再計算ができませんでした: {ex}")
    return {"recalculated": calc_n, "checked": check_n, "changes": changes}


def recalc_all(est: Optional[Estimator] = None, scope: str = "all") -> int:
    est = est or Estimator()
    n = 0
    for p, rec in load_many(iter_json(scope)):
        if (rec.get("extraction") or {}).get("status") == "TODO":
            continue                       # 事実が未入力のものは計算しない
        try:
            st = p.stat()
            run_check(rec, est)                 # 書き方の検査(run.py check と同じ)もここで(2026-10-29。AIに頼まなくてよい)
            save(p, est.apply(rec))
            keep_mtime(p, st)   # 再計算は「データの更新」ではないので、ファイルの更新日時を元に戻す(一覧の更新日に使う)
            n += 1
        except FileNotFoundError:
            pass                            # 計算中に【2】→【3】へ移った(見回り)だけ。次の回に計算する(2026-12-11 赤字を出さない)
        except PermissionError as ex:       # NASで使用中 → そのファイルだけ飛ばす
            print(f"保存できませんでした(使用中?): {p} … {ex}")
        except Exception as ex:  # noqa: BLE001  1つの図面のおかしなデータで、全部の再計算が止まらないように
            print(f"再計算できませんでした: {p.name} … {type(ex).__name__}: {ex}")
    return n


def move_folder_to_done(folder: str) -> Path:
    src = WORK / folder
    dst = DONE / folder
    DONE.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        for f in src.rglob("*"):
            if f.is_file():
                t = dst / f.relative_to(src)
                t.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(f), t)
        if not any(f.is_file() for f in src.rglob("*")):
            shutil.rmtree(src, ignore_errors=True)   # 空になった【2】のフォルダは残さない
        _moved(src)
        return dst
    shutil.move(str(src), dst)
    _moved(src)
    return dst


def _folder_states(base: Path) -> dict:
    """フォルダ名 → そのフォルダのページの extraction.status の一覧。"""
    out: dict = {}
    for p, rec in load_many(sorted(base.glob("*/*_p*.json"))):
        out.setdefault(p.parent.name, []).append((p, (rec.get("extraction") or {}).get("status")))
    return out


def move_done_folders(only=None) -> list:
    """【2】見積もり中 の解析が終わったページを【3】へ移す(アプリの仕事。AIのトークンを使わない。2026-10-23)。
    ページ単位: TODO のページだけ【2】に残す(ユーザー指示 2026-10-23)。フォルダのページが全部移ったら残り(_original など)も移す。
    only = 移してよいフォルダ名の集まり(None = 全部)。使用中で動かせない物は次回に回す。動かしたフォルダ名を返す。"""
    moved = []
    for folder, sts in _folder_states(WORK).items():
        if only is not None and folder not in only:
            continue                       # 今回の解析の対象外(ユーザーが【2】へ戻したばかりのフォルダなど)は動かさない
        done = [p for p, st in sts if st not in (None, "TODO")]
        if not done:
            continue
        try:
            if len(done) == len(sts):
                move_folder_to_done(folder)
            else:
                dst = DONE / folder
                dst.mkdir(parents=True, exist_ok=True)
                for p in done:
                    for f in p.parent.glob(p.stem + ".*"):     # 同じページの .json / .pdf / .png
                        shutil.move(str(f), dst / f.name)
                _moved(dst)
            moved.append(folder)
        except OSError as ex:
            print(f"【3】へ移せませんでした(使用中?): {folder} … {ex}")
    return moved


PRIORITY_FILE = CACHE / "priority_queue.txt"


def _sort_key(i: str, p, rec: dict) -> tuple:
    pr = (rec.get("extraction") or {}).get("priority")
    return (0 if pr else 1, str(pr or ""), processed_at(rec, p) if p else "", i)


def order_pages(ids) -> list:
    """解析の順番: 「優先」を付けたページ(付けた順)→ 取り込みが古い順(ユーザー指示 2026-10-23)。
    2026-11-19: 1ページずつ find()(【2】【3】を全部 glob)すると TODO が数百ページの時にNASで数分かかり「図面解析」が無反応に見えたので、
    場所の一覧を1回だけ作って引く"""
    ids = list(dict.fromkeys(ids))
    idx = {}
    if ids:
        for q in iter_json("work"):
            idx.setdefault(q.stem, q)
    rows = []
    for i in ids:
        p = idx.get(i) or find(i)
        rec = load(p) if p else {}
        rows.append(_sort_key(i, p, rec))
    return [r[-1] for r in sorted(rows)]


# 解析AIを起動する前の準備(【2】を読んで解析待ちを数える)の進み具合。画面に「解析の準備中 ○/●件」と出す(2026-11-19 ユーザー指示)
PREP = {"active": False, "step": "", "done": 0, "total": 0}


def _counting(paths, step: str):
    """PREP が有効な時(解析AIの起動前)だけ、読んだ件数を数える"""
    paths = list(paths)
    if PREP["active"]:
        PREP.update(step=step, done=0, total=len(paths))
    for p in paths:
        yield p
        if PREP["active"]:
            PREP["done"] += 1


def _todo_rows() -> list:
    """[(id, path, rec)] 【2】で TODO のもの。優先 → 取り込みが古い順。ファイルの読み込みは1回だけ"""
    rows = [(p.stem, p, r) for p, r in load_many(_counting(iter_json("work"), "解析待ちの図面を数えています"), cached=True)
            if (r.get("extraction") or {}).get("status") == "TODO" and not (r.get("extraction") or {}).get("reuse_wait")]   # 流用待ちは解析しない(2026-11-20)
    return sorted(rows, key=lambda x: _sort_key(x[0], x[1], x[2]))


def todo_pages() -> list:
    return [r[0] for r in _todo_rows()]


def write_priority_queue() -> list:
    """優先ページの一覧ファイル(AIが1ページ終わるごとに見る)。まだ TODO の物だけ、優先を付けた順。"""
    ids = [i for i, _p, rec in _todo_rows() if (rec.get("extraction") or {}).get("priority")]
    try:
        PRIORITY_FILE.parent.mkdir(parents=True, exist_ok=True)
        PRIORITY_FILE.write_text("".join(f"{i}\n" for i in ids), encoding="utf-8")
    except OSError as ex:
        print(f"優先の一覧を書けませんでした: {ex}")
    return ids


def set_priority(ids, on: bool = True) -> int:
    """TODO のページに「優先」を付ける/外す。今の解析は止めない(AIは1ページ終わるごとに一覧を見る)。"""
    n = 0
    now = datetime.now().isoformat(timespec="seconds")
    for i in ids:
        p = find(i)
        if not p:
            continue
        rec = load(p)
        ext = rec.setdefault("extraction", {})
        if ext.get("status") != "TODO":
            continue
        if on and not ext.get("priority"):
            ext["priority"] = now
        elif not on:
            ext.pop("priority", None)
        else:
            continue
        st = p.stat()
        save(p, rec)
        keep_mtime(p, st)
        n += 1
    write_priority_queue()
    return n


def reset_returned_folders() -> list:
    """ユーザーが【3】から【2】へ戻したフォルダ(全ページ解析済みのまま【2】にある)を、もう一度解析する対象にする。
    読み取り内容(事実)と fact_edits はそのまま残し、extraction.status だけ TODO に戻す。戻したページIDを返す。"""
    pages = []
    for folder, sts in _folder_states(WORK).items():
        if sts and all(st not in (None, "TODO") for _, st in sts):
            for p, st in sts:
                rec = load(p)
                ext = rec.setdefault("extraction", {})
                ext["status"] = "TODO"
                ext["reanalyze"] = {"from_status": st, "at": datetime.now().isoformat(timespec="seconds"), "by": "【3】から【2】へ戻された"}
                save(p, rec)
                pages.append(p.stem)
    return pages


# ---- 【2】の見張り(ユーザー指示 2026-10-23「TODOじゃなくなったのを見つけたら自動で【3】へ」)
_SWEEP_FILE = CACHE / "todo_seen.json"
SWEEP_GRACE_SEC = 60          # AIが書き終えてから60秒は動かさない(書いている途中のファイルを動かさないため)


def _move_page(p: Path) -> None:
    """1ページ(.json/.pdf/.png)を【3】の同じフォルダ名へ。フォルダにページが残らなければ残り(_original など)も移す。"""
    folder = p.parent.name
    dst = DONE / folder
    dst.mkdir(parents=True, exist_ok=True)
    for f in p.parent.glob(p.stem + ".*"):
        shutil.move(str(f), dst / f.name)
    _moved(dst)
    if not any(p.parent.glob("*_p*.json")):
        move_folder_to_done(folder)


import threading as _th
_SWEEP_LOCK = _th.Lock()


def sweep() -> dict:
    with _SWEEP_LOCK:                 # 30秒ごとの見回りと解析の終わりが重ならないように
        return _sweep()


def _sweep() -> dict:
    """【2】を見回る。アプリが30秒ごとと解析の終わりに呼ぶ(AIのトークンは使わない)。
    - TODO のページ … 覚えておく(「解析待ちだった」印)
    - TODO でなくなったページ(前に TODO だったのを覚えている) … AIの解析が終わった → 【3】へ移す
    - 前に TODO だった覚えが無いのに TODO でないページ … ユーザーが【3】から戻した → TODO に戻して解析し直す(読み取り内容は残す)
    初めて動く時(覚えが無い時)は、今【2】にある解析済みは全部【3】へ移す。"""
    try:
        from . import archive
        if archive.pending():             # 途中で止まった archive の移動を続ける
            archive.resume()
    except Exception as ex:  # noqa: BLE001
        print(f"archive の移動の再開ができませんでした: {ex}")
    first = not _SWEEP_FILE.exists()
    try:
        seen = set(json.loads(_SWEEP_FILE.read_text(encoding="utf-8"))) if not first else set()
    except (OSError, ValueError):
        seen, first = set(), True
    moved, back, todo = [], [], []
    now = time.time()
    for p, rec in load_many(_counting(sorted(WORK.glob("*/*_p*.json")), "【2】の図面を確かめています")):
        st = (rec.get("extraction") or {}).get("status")
        try:                                       # 人の値を守る(AIが書き換えていたら戻し、違いを ai_conflicts に残す)
            if reconcile_human(rec):
                ms = p.stat()
                save(p, rec)
                keep_mtime(p, ms)
        except Exception as ex:  # noqa: BLE001
            print(f"人の値の照合ができませんでした: {p.name} … {ex}")
        if st in (None, "TODO"):
            seen.add(p.stem)
            if not (rec.get("extraction") or {}).get("reuse_wait"):
                todo.append(_sort_key(p.stem, p, rec))
            continue
        if p.stem in seen or first:
            try:
                if now - p.stat().st_mtime < SWEEP_GRACE_SEC:
                    continue
                note_ai_finished([p])
                _move_page(p)
                seen.discard(p.stem)
                moved.append(p.stem)
            except OSError as ex:
                print(f"【3】へ移せませんでした(使用中?): {p.name} … {ex}")
        else:
            ext = rec.setdefault("extraction", {})
            ext["status"] = "TODO"
            ext["reanalyze"] = {"from_status": st, "at": datetime.now().isoformat(timespec="seconds"), "by": "【3】から【2】へ戻された"}
            save(p, rec)
            seen.add(p.stem)
            back.append(p.stem)
            todo.append(_sort_key(p.stem, p, rec))
    try:
        _SWEEP_FILE.parent.mkdir(parents=True, exist_ok=True)
        _SWEEP_FILE.write_text(json.dumps(sorted(seen), ensure_ascii=False), encoding="utf-8")
    except OSError as ex:
        print(f"見張りの記録を書けませんでした: {ex}")
    write_todo_queue([t[-1] for t in sorted(todo)])
    if moved or first or not INDEX_FILE.exists():
        write_analyzed_index()            # 【3】が増えたら索引も作り直す
    return {"moved": moved, "back": back}


TODO_QUEUE_FILE = PRIORITY_FILE.parent / "todo_queue.txt"


def mark_seen(stems) -> None:
    """見回りの「解析待ちだった」印を付ける(流用で解析済みにしたページを、見回りが「人が戻した」と思わずに【3】へ移すため。2026-11-20)"""
    with _SWEEP_LOCK:
        try:
            seen = set(json.loads(_SWEEP_FILE.read_text(encoding="utf-8"))) if _SWEEP_FILE.exists() else set()
        except (OSError, ValueError):
            seen = set()
        seen.update(stems)
        try:
            _SWEEP_FILE.parent.mkdir(parents=True, exist_ok=True)
            _SWEEP_FILE.write_text(json.dumps(sorted(seen), ensure_ascii=False), encoding="utf-8")
        except OSError as ex:
            print(f"見張りの記録を書けませんでした: {ex}")


def write_todo_queue(ids: list) -> None:
    """解析待ちの順番(優先 → 古い順。先頭50)。30秒ごとの見回りで書く(変わった時だけ)。
    run.py を使えないAIが「次に読むページ」をここから取る。空のファイル = 解析待ちなし(2026-11-20)"""
    body = "".join(f"{i}\n" for i in ids[:50])
    try:
        if TODO_QUEUE_FILE.exists() and TODO_QUEUE_FILE.read_text(encoding="utf-8") == body:
            return
        TODO_QUEUE_FILE.parent.mkdir(parents=True, exist_ok=True)
        TODO_QUEUE_FILE.write_text(body, encoding="utf-8")
    except OSError as ex:
        print(f"解析待ちの順番を書けませんでした: {ex}")


# ---- 解析済みの索引(読み取りAIが「似た図面」を探す時に最初に見る。ユーザー提案 2026-10-23)
from .paths import DATA as _DATA
INDEX_FILE = _DATA / "db" / "解析済み索引.tsv"
_INDEX_COLS = ["客先", "図番", "品名", "材質", "加工", "精度", "サイズ", "穴", "タップ", "段取り", "重切削", "軽切削", "人確認", "JSON"]


def write_analyzed_index() -> int:
    """【3】(と【2】の解析済み)の図面を1行ずつ並べた小さな表を作る。AIはこれを grep して似た図面を1〜2件選び、その JSON だけ開く。
    人が訂正・決定・実績を入れた図面は「人確認=○」(見本として信用できる)。"""
    rows = []
    recs = [(p, rec) for p, rec in load_many(iter_json("all"), cached=True) if (rec.get("extraction") or {}).get("status") not in (None, "TODO")]
    try:                                    # 客先マスタに無い客先は、ここでアプリが登録する(AIのトークンを使わない。2026-10-23)
        from . import customers
        ctx, n_set, n_back = customers.context(), 0, 0
        for i, (p, old) in enumerate(recs):                  # 客先の決め方(設定 → 客先)を当てはめる(2026-12-25)
            t = {**old, **{k: copy.deepcopy(old.get(k) or {}) for k in ("header", "quality")}, "customer_fix": dict(old.get("customer_fix") or {})}
            if not (old.get("customer_fix") and customers.undo_fix(t, _user_customer(old))) and not customers.decide(t, ctx, _user_customer(old)):
                continue
            st, now_rec = p.stat(), load(p)
            u = _user_customer(now_rec)
            back, put = customers.undo_fix(now_rec, u), customers.decide(now_rec, ctx, u)
            if back or put:
                save(p, now_rec)
                keep_mtime(p, st)
                recs[i] = (p, now_rec)
                n_back, n_set = n_back + back, n_set + put
        if n_back:
            print(f"客先を元に戻しました: {n_back} 枚(前からある図面は変えない決まりにしたため)")
        if n_set:
            print(f"客先を決め方の設定に合わせました: {n_set} 枚")
        cr = customers.scan_and_register(recs)
        for p, _old in cr["fixed"]:
            st = p.stat()
            now_rec = load(p)               # 保存するので正本を読み直してから直す
            if not customers.scan_and_register([(p, now_rec)])["fixed"]:
                continue
            save(p, now_rec)
            keep_mtime(p, st)
        if cr["added"]:
            print(f"客先マスタに登録しました: {', '.join(cr['added'])}")
    except Exception as ex:  # noqa: BLE001
        print(f"客先マスタの自動登録ができませんでした: {ex}")
    for p, rec in recs:
        if rec.get("page_kind") not in (None, "drawing", "assembly_drawing"):
            continue
        h, m, d, f = rec.get("header") or {}, rec.get("material") or {}, rec.get("dimensions") or {}, rec.get("features") or {}
        size = (f"φ{d.get('diameter_mm')}x{d.get('length_mm')}" if d.get("diameter_mm") else "x".join(str(x) for x in d.get("finished_sizes") or []))
        holes = sum(int(x.get("count") or 0) for x in f.get("holes") or [] if isinstance(x, dict))
        taps = sum(int(x.get("count") or 0) for x in f.get("holes") or [] if isinstance(x, dict) and "tap" in str(x.get("kind")))
        human = "○" if (rec.get("fact_edits") or (rec.get("adjust") or {}).get("decided") or rec.get("actual")) else ""
        rel = p.relative_to(WORK.parent).as_posix()
        vals = [h.get("customer"), h.get("drawing_no"), h.get("part_name"), m.get("grade"), rec.get("process_main"), rec.get("precision_class"),
                size, holes or "", taps or "", f.get("setups_estimated"), f.get("heavy_cut_count"), f.get("light_cut_count"), human, rel]
        rows.append(["" if v is None else str(v).replace("\t", " ").replace("\n", " ") for v in vals])
    rows.sort(key=lambda r: (r[0], r[4], r[3], r[1]))
    try:
        INDEX_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = INDEX_FILE.with_suffix(".tmp")
        tmp.write_text("\t".join(_INDEX_COLS) + "\n" + "".join("\t".join(r) + "\n" for r in rows), encoding="utf-8")
        _retry(lambda: os.replace(tmp, INDEX_FILE))
    except OSError:
        pass                                # 別の処理が読んでいて書けない時は次の回に書く(2026-12-11 赤字を出さない)
    return len(rows)


def same_case_done(page_id: str, limit: int = 3) -> list:
    """同じ案件(フォルダ名の最初の _ まで)の解析済みページ。依頼文に「似た図面の候補」として添える(AIが探す手間を省く)"""
    case = page_id.split("_", 1)[0]
    out = []
    for base in (DONE, WORK):
        for p in sorted(base.glob(f"{case}_*/*_p*.json")):
            if p.stem == page_id:
                continue
            try:
                st = (load(p).get("extraction") or {}).get("status")
            except (OSError, ValueError):
                continue
            if st not in (None, "TODO"):
                out.append(p.relative_to(WORK.parent).as_posix())
                if len(out) >= limit:
                    return out
    return out


# ---- 「再解析」ボタン(ユーザー指示 2026-10-23): ユーザーのコメント付きで【3】→【2】へ戻し、AIに読み直させる
def user_memos(rec: dict) -> list:
    """そのページに人が書いたメモ(訂正のメモ・変更のメモ)。新しい順・重複なし"""
    out = []
    for e in reversed(rec.get("fact_edits") or []):
        if e.get("note"):
            out.append({"kind": "訂正のメモ", "at": e.get("at"), "text": e["note"], "field": e.get("label") or e.get("field")})
    for e in reversed(rec.get("adjust_history") or []):
        if e.get("note"):
            out.append({"kind": "変更のメモ", "at": e.get("at"), "text": e["note"]})
    if (rec.get("adjust") or {}).get("note"):
        out.append({"kind": "変更のメモ", "at": None, "text": rec["adjust"]["note"]})
    seen, uniq = set(), []
    for m in out:
        if m["text"] not in seen:
            seen.add(m["text"]); uniq.append(m)
    return uniq


def fill_missing(rec: dict, tmpl: dict) -> list:
    """古い JSON に足りない項目を、今のひな形から「足すだけ」(あるものは変えない)。足した項目名を返す"""
    added = []

    def walk(dst, src, path):
        for k, v in src.items():
            if k not in dst:
                dst[k] = json.loads(json.dumps(v))
                added.append(path + k)
            elif isinstance(v, dict) and isinstance(dst[k], dict):
                walk(dst[k], v, path + k + ".")
    walk(rec, tmpl, "")
    return added


def request_reanalyze(rec_id: str, comment: str, by: str = "user") -> dict:
    """ユーザーのコメント付きで再解析を頼む。【3】にあれば同じフォルダ名で【2】へ戻し、TODO + 優先にする。
    読み取り内容・人の訂正(fact_edits)・人の調整(adjust)・決定・実績はそのまま残す(上書きしない)。"""
    comment = (comment or "").strip()
    if not comment:
        raise ValueError("再解析のコメントを書いてください(何が違うか)")
    p = find(rec_id)
    if not p:
        raise ValueError(f"見つかりません: {rec_id}")
    rec = load(p)
    from .ingest import skeleton
    added = fill_missing(rec, skeleton(rec_id.rsplit("_p", 1)[0], 1, "", "", [], 0))
    for k in ("id", "schema_version", "source", "provenance"):      # ひな形の値で足してはいけない物
        if k in added:
            added.remove(k)
    now = datetime.now().isoformat(timespec="seconds")
    ext = rec.setdefault("extraction", {})
    req = {"comment": comment, "at": now, "by": by, "from_status": ext.get("status"), "from_by": ext.get("by"),
           "memos": user_memos(rec)[:10], "filled_fields": added}
    rec.setdefault("reanalyze_history", []).append(req)
    ext["status"] = "TODO"
    ext["reanalyze"] = dict(req, by="ユーザー(再解析ボタン)")
    if rec.get("quote_target") is False and rec.get("skip_reason"):   # SKIP にしていた図面を読み直す時は、見積対象に戻す(AIがまた判断する)
        rec["quote_target"] = None
        rec["skip_reason"] = None
    (rec.get("quality") or {}).pop("user_ok", None)
    ext["priority"] = ext.get("priority") or now
    if DONE in p.parents:                       # 【3】→【2】(ページの .json/.pdf/.png を同じフォルダ名へ)
        dst = WORK / p.parent.name
        dst.mkdir(parents=True, exist_ok=True)
        save(p, rec)
        for f in p.parent.glob(p.stem + ".*"):
            shutil.move(str(f), dst / f.name)
        _moved(dst)
        p = dst / p.name
        try:
            seen = set(json.loads(_SWEEP_FILE.read_text(encoding="utf-8"))) if _SWEEP_FILE.exists() else set()
            seen.add(p.stem)
            _SWEEP_FILE.write_text(json.dumps(sorted(seen), ensure_ascii=False), encoding="utf-8")
        except (OSError, ValueError):
            pass
    else:
        save(p, rec)
    write_priority_queue()
    return {"id": rec_id, "path": str(p), "filled": added}


# ---- 一括修正(ユーザー指示 2026-10-23)。どの項目を出すかは config/ui.yaml の bulk_fields
STATUS_CHOICES = ["TODO", "SKIP", "OK", "NEEDS_REVIEW"]


def set_status(rec: dict, status: str, by: str = "user") -> Optional[dict]:
    """状態を人が変える(TODO 以外)。変えた履歴を返す。TODO(再解析)は request_reanalyze で"""
    now = datetime.now().isoformat(timespec="seconds")
    q = rec.setdefault("quality", {})
    ext = rec.setdefault("extraction", {})
    old = "TODO" if ext.get("status") == "TODO" else ((rec.get("estimate") or {}).get("status") or q.get("status"))
    if status == old:
        return None
    if status == "SKIP":
        rec["quote_target"] = False
        rec["skip_reason"] = "ユーザーがSKIPにした(一括修正)"
        if ext.get("status") == "TODO":
            ext["status"] = "SKIP"          # 解析しない。見回りで【3】へ移る
        q["status"] = "SKIP"
    else:
        if ext.get("status") == "TODO":
            # 解析済みをユーザーが TODO に戻した図面は、前の解析の基本情報が残っているので
            # 一括修正で 要確認/OK に戻せる(ユーザー指示 2026-10-27)。一度も解析していない図面は不可
            prev = [h for h in (rec.get("reanalyze_history") or []) + [ext.get("reanalyze") or {}]
                    if h.get("from_status") not in (None, "TODO")]
            if not prev:
                raise ValueError("まだ一度も解析していないので TODO から変えられません(解析を待つか SKIP にしてください)")
            last = prev[-1]
            ext["status"] = last.get("from_status") if last.get("from_status") != "SKIP" else "DONE"
            if last.get("from_by"):
                ext["by"] = last["from_by"]
            r = ext.pop("reanalyze", None)
            ext.pop("priority", None)
            rec.setdefault("reanalyze_history", []).append({"at": now, "by": by, "canceled": True,
                "comment": "一括修正で TODO を取り消し(前の解析結果に戻した)", "canceled_request": (r or {}).get("comment")})
        if rec.get("quote_target") is False:
            rec["quote_target"] = True
            rec["skip_reason"] = None
        if ext.get("status") == "SKIP":
            ext["status"] = "TODO" if status == "TODO" else "DONE"
        q["status"] = status
        q["user_ok"] = status == "OK"
        if status == "OK":
            for r in q.get("review_reasons") or []:
                q.setdefault("resolved_reasons", []).append({"reason": r, "at": now, "by": by, "note": "一括修正でOK"})
            q["review_reasons"] = []
    h = {"at": now, "by": by, "field": "status", "label": "状態(一括修正)", "old": old, "new": status}
    rec.setdefault("fact_edits", []).append(h)
    return h


def bulk_edit(ids, patch: dict, status: Optional[str] = None, comment: str = "", note: str = "", est=None) -> dict:
    """チェックした図面をまとめて直す。patch = {項目キー: 値}(facts.FIELDS のキー)。status = TODO/SKIP/OK/NEEDS_REVIEW。
    TODO は「再解析」と同じ(【2】へ戻して優先で読み直し。コメントが無ければ定型文)。人の値の履歴は fact_edits に残る。"""
    from . import facts
    if status in ("ARCHIVE", "RESTORE", "DELETE"):       # 【7】archive への移動・戻す・SKIPの削除(2026-10-30)
        from . import archive
        if patch:
            return {"done": [], "reanalyze": [], "errors": ["archive・戻す・削除は、ほかの項目と一緒に変えられません"]}
        return archive.run(ids, status)
    est = est or Estimator()
    if status == "UNDO_TODO":              # 間違って TODO に戻した解析済みを、前の解析結果のまま解析済みに戻す(再解析のトークンを使わない。2026-10-30)
        done, errs = [], []
        for i in ids:
            try:
                p = find(i)
                if not p:
                    raise ValueError("見つかりません")
                rec = load(p)
                if not _can_undo_todo(rec):
                    raise ValueError("TODO に戻した解析済みではありません(前の解析結果がありません)")
                st = (rec.get("estimate") or {}).get("status") or (rec.get("quality") or {}).get("status")
                set_status(rec, st if st in ("OK", "NEEDS_REVIEW") else "NEEDS_REVIEW", by="user")
                rec = est.apply(rec)
                save(p, rec)
                done.append(i)
            except Exception as ex:  # noqa: BLE001
                errs.append(f"{i}: {ex}")
        return {"done": done, "reanalyze": [], "errors": errs}
    done, back, errs = [], [], []
    for i in ids:
        try:
            if status == "TODO":
                request_reanalyze(i, comment or "ユーザーが一括修正でTODOに戻した(コメントなし。図面を読み直す)")
                back.append(i)
            p = find(i)
            if not p:
                raise ValueError("見つかりません")
            rec = load(p)
            ch = []
            patch_i = dict(patch or {})
            ms = patch_i.pop("material_source", None)   # 材料費の元: quote = 材料屋の見積 / calc = 解析結果(2026-10-29。人が入れた材料費があればそれが優先)
            if ms in ("quote", "calc"):
                adj = rec.setdefault("adjust", {})
                old_ms = adj.get("material_source") or "quote"
                if ms == "calc":
                    adj["material_source"] = "calc"
                else:
                    adj.pop("material_source", None)
                if old_ms != ms:
                    rec.setdefault("adjust_history", []).append({"at": datetime.now().isoformat(timespec="seconds"), "by": "user",
                                                                "fields": ["material_source"], "note": note or "一括修正",
                                                                "old": old_ms, "new": ms})
                    ch.append({"field": "material_source", "old": old_ms, "new": ms})
            if status and status != "TODO":         # 状態を先に(訂正で TODO が解析済みに変わる前に)
                h = set_status(rec, status)
                if h:
                    ch.append(h)
            if patch_i:
                ext0 = dict(rec.get("extraction") or {})
                ch_p = facts.apply_patch(rec, patch_i, by="user", note=note or "一括修正")
                record_human(i, ch_p)
                ch += ch_p
                if ext0.get("status") in ("TODO", "SKIP"):     # 客先・分類を直しただけで「解析済み」にしない
                    for k in ("status", "by", "at"):
                        rec["extraction"][k] = ext0.get(k)
            if ch or status == "TODO":
                if (rec.get("extraction") or {}).get("status") != "TODO":
                    rec = est.apply(rec)
                save(p, rec)
            done.append(i)
        except Exception as ex:  # noqa: BLE001
            errs.append(f"{i}: {ex}")
    return {"done": done, "reanalyze": back, "errors": errs}


# ---- 人の値を守る(ユーザー指示 2026-10-24)
# 解析前でも後でも、人が図面詳細・一覧・一括修正で入れた事実は db/human_facts.jsonl にも残す(AIが書き換えられない場所)。
# AIが同じ項目に違う値を書いたら、人の値に戻し、AIの値は ai_conflicts に残す(図面詳細の「読取内容」で色を変えて出し、
# 「解析反映」でAIの値を採れる)。人の入力中に解析が終わって【3】へ移っても、保存は図面IDで探すので失われない。
from .paths import DATA as _DATA2
HUMAN_LOG = _DATA2 / "db" / "human_facts.jsonl"
_HUMAN = {"mtime": None, "data": {}}
_HUMAN_LOCK = __import__("threading").Lock()


def record_human(rec_id: str, changes: list) -> None:
    """人の訂正(facts.apply_patch の戻り値)を記録する。auto(正規値の引き直し)と要確認の片付けは除く"""
    rows = [{"id": rec_id, "field": c["field"], "value": c.get("new"), "at": c.get("at"), "phase": c.get("phase") or "after_ai",
             "note": c.get("note")} for c in changes or [] if c.get("by") not in ("auto",) and c.get("field") not in ("review_reason", "status")]
    if not rows:
        return
    with _HUMAN_LOCK:
        HUMAN_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(HUMAN_LOG, "a", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")


def human_values(rec_id: str) -> dict:
    """その図面で人が最後に入れた値 {項目キー: {"value","at","phase"}}"""
    try:
        m = HUMAN_LOG.stat().st_mtime
    except OSError:
        return {}
    with _HUMAN_LOCK:
        if _HUMAN["mtime"] != m:
            data: dict = {}
            for l in HUMAN_LOG.read_text(encoding="utf-8").splitlines():
                try:
                    r = json.loads(l)
                except ValueError:
                    continue
                data.setdefault(r["id"], {})[r["field"]] = r
            _HUMAN.update(mtime=m, data=data)
        return dict(_HUMAN["data"].get(rec_id) or {})


def reconcile_human(rec: dict) -> bool:
    """人の値を守る。AIが違う値を書いていたら人の値に戻し、AIの値を ai_conflicts に残す。変えたら True"""
    from . import facts
    logged = human_values(rec.get("id") or "")
    hv = dict(logged)
    fe = rec.setdefault("fact_edits", []) if logged else (rec.get("fact_edits") or [])
    changed = False
    for key, h in logged.items():                  # AIが JSON を書き直して訂正の履歴が消えていたら、記録から戻す(一覧の鉛筆マーク・解析前の色のため)
        if not any(e.get("field") == key and e.get("new") == h["value"] for e in fe):
            f0 = __import__("quote.facts", fromlist=["BY_KEY"]).BY_KEY.get(key) or {}
            fe.append({"at": h.get("at"), "by": "user", "field": key, "label": f0.get("label", key), "old": None, "new": h["value"],
                       "phase": h.get("phase") or "after_ai", "note": (h.get("note") or "") + "(人の値の記録から戻した)"})
            changed = True
    for e in rec.get("fact_edits") or []:          # 記録(human_facts.jsonl)を始める前の人の訂正も守る
        k = e.get("field")
        if k and k not in hv and e.get("by") not in ("auto",) and k not in ("review_reason", "status"):
            hv[k] = {"value": e.get("new"), "at": e.get("at"), "phase": e.get("phase") or "after_ai"}
    if not hv:
        return changed
    conf = rec.get("ai_conflicts") or {}
    ai_done = (rec.get("extraction") or {}).get("status") not in (None, "TODO")
    for key, h in hv.items():
        f = facts.BY_KEY.get(key)
        if not f:
            continue
        cur = facts.get(rec, f["path"])
        if cur != h["value"]:
            if ai_done and cur not in (None, "", [], {}):
                conf[key] = {"ai": cur, "at": datetime.now().isoformat(timespec="seconds"), "human": h["value"]}
            facts._set(rec, f["path"], h["value"])
            changed = True
        elif key in conf and conf[key].get("ai") == cur:
            conf.pop(key)
            changed = True
    for key in [k for k, c in conf.items() if k in hv and c.get("human") != hv[k]["value"]]:
        conf[key]["human"] = hv[key]["value"]
    if conf or "ai_conflicts" in rec:
        if rec.get("ai_conflicts") != conf:
            changed = True
        rec["ai_conflicts"] = conf
        if not conf:
            rec.pop("ai_conflicts", None)
    return changed


def adopt_ai(rec_id: str, keys=None) -> dict:
    """「解析反映」: 不一致の項目でAIの値を採る(keys=None なら全部=一括解析反映)。人の判断として記録する"""
    from . import facts
    p = find(rec_id)
    if not p:
        raise ValueError(f"見つかりません: {rec_id}")
    rec = load(p)
    conf = rec.get("ai_conflicts") or {}
    use = [k for k in (keys or list(conf)) if k in conf]
    if not use:
        return {"changes": [], "path": p}
    patch = {}
    for k in use:
        v = conf[k]["ai"]
        f = facts.BY_KEY.get(k) or {}
        patch[k] = " × ".join(str(x) for x in v) if f.get("type") == "sizes" and isinstance(v, list) else \
                   (json.dumps(v, ensure_ascii=False) if f.get("type") == "json" else v)
    ch = facts.apply_patch(rec, patch, by="user", note="解析反映(AIの値を採用)")
    for k in use:
        conf.pop(k, None)
    if conf:
        rec["ai_conflicts"] = conf
    else:
        rec.pop("ai_conflicts", None)
    record_human(rec_id, ch)
    save(p, rec)
    return {"changes": ch, "path": p}


# ---- テックス自動入力の記録(2026-10-29) ---------------------------------------------------
def mark_techs_done(ids, result: Optional[dict] = None) -> int:
    """「自動入力」で選んだ全行がテックスに入った → 各図面に techs_input を残す(前の「入力後の訂正」は消す)"""
    now = datetime.now().isoformat(timespec="seconds")
    n = 0
    for i in ids:
        p = find(i)
        if not p:
            continue
        rec = load(p)
        hist = (rec.get("techs_input") or {}).get("history") or []
        if rec.get("techs_input"):
            hist = (hist + [{k: v for k, v in rec["techs_input"].items() if k != "history"}])[-10:]
        rec["techs_input"] = {"at": now, "files": [Path(x).name for x in (result or {}).get("moved") or []],
                              "rows": (result or {}).get("total"), **({"history": hist} if hist else {})}
        save(p, rec)
        n += 1
    return n


def mark_techs_edit(ids) -> int:
    """テックス入力済みの図面を人が直した日時(印が「テックス入力済みからの人の訂正」になる)"""
    now = datetime.now().isoformat(timespec="seconds")
    n = 0
    for i in ids:
        p = find(i)
        if not p:
            continue
        rec = load(p)
        ti = rec.get("techs_input")
        if not ti:
            continue
        ti["edited_at"] = now
        ti["n_edits"] = int(ti.get("n_edits") or 0) + 1
        save(p, rec)
        n += 1
    return n



def clear_techs(ids) -> int:
    """テックス入力済みの印を消す(人が印をダブルクリック)。記録は techs_input_history に残す"""
    now = datetime.now().isoformat(timespec="seconds")
    n = 0
    for i in ids:
        p = find(i)
        if not p:
            continue
        rec = load(p)
        ti = rec.pop("techs_input", None)
        if not ti:
            continue
        rec["techs_input_history"] = ((rec.get("techs_input_history") or []) + [{**ti, "cleared_at": now}])[-10:]
        save(p, rec)
        n += 1
    return n


def set_material_source(rec_id: str, source: Optional[str], est=None, by: str = "user", supplier: Optional[str] = None,
                        clear_user: bool = False) -> dict:
    """材料費の元をこの図面だけ切り替える(一覧の「白」アイコン。2026-10-29)
    source: "quote" = 材料屋の見積(人の値より優先) / "calc" = 人の値、無ければ解析結果 / None = 初期(人 > 材料屋 > 解析)"""
    p = find(rec_id)
    if not p:
        raise ValueError("図面が見つかりません")
    rec = load(p)
    adj = rec.setdefault("adjust", {})
    old = adj.get("material_source")
    if source in ("quote", "calc"):
        adj["material_source"] = source
    else:
        adj.pop("material_source", None)
    if source == "quote" and supplier:                # 原価タブの材料屋ボタン: その材料屋の見積を使う(2026-10-30)
        adj["material_supplier"] = supplier
    elif source != "quote":
        adj.pop("material_supplier", None)
    if clear_user and adj.get("material_yen") not in (None, ""):   # 原価タブの「解析反映」: ユーザー入力を消す
        rec.setdefault("adjust_history", []).append({"at": datetime.now().isoformat(timespec="seconds"), "by": by,
                                                    "fields": ["material_yen"], "old": adj.get("material_yen"), "new": None})
        adj.pop("material_yen", None)
    if old != adj.get("material_source"):
        rec.setdefault("adjust_history", []).append({"at": datetime.now().isoformat(timespec="seconds"), "by": by,
                                                    "fields": ["material_source"], "old": old, "new": adj.get("material_source")})
    est = est or Estimator()
    rec = est.apply(rec)
    if source == "quote" and ((rec.get("estimate") or {}).get("material") or {}).get("picked") == "自動":      # 自動と同じ材料屋に戻した = 自動に戻す(後で値段が変われば、また安い方を選ぶ。2026-12-24 ユーザー指示)
        adj = rec["adjust"]
        adj.pop("material_source", None)
        adj.pop("material_supplier", None)
        rec = est.apply(rec)
    save(p, rec)
    return summary(rec, p)

