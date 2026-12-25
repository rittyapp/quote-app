"""訂正画面の「金額の計算と決定」: 計算の内訳を見ながら、定数・補正を変えて原価と売価を決める。

ユーザー指示 2026-10-22:
  「読み取り訂正の所に金額計算も表示して、直接 定数や補正を変えながら原価と売価を決めたい。修正された原価と売価を出す。
    仕入れ先候補や実績も入力したい。見積もりするAIは情報を推測してデータを作る」
  変えた値をどこまで効かせるか → 「選べるようにする」(この図面だけ / 全体のルール)

JSON(図面1ページ)に足す項目:
  adjust.rule_overrides  この図面だけのルール {"charge_rates": {"MILL": 6000}, "sell_factor": 1.3}
  adjust.minutes         この図面だけの工程の分数 {"part:外形・面": 12}
  adjust.material_yen    この図面だけの材料費(円/個)
  adjust.drawing_factor  図面補正(前からある)
  adjust.decided         人が決めた原価・売価 {"cost", "unit_price", "qty", "note", "at", "by"}
  adjust_history         上の変更の履歴(足すだけ)
  sourcing.candidates    人が入れた仕入れ先候補 [{"supplier", "process", "quote_yen", "note", "at"}]
  ai_estimate            見積もりAIの推定(人の値とは別。画面では「AI推定」と出す)
                         {"by", "at", "supplier_candidates": [{"supplier", "reason", "confidence"}],
                          "buy_price": {"unit_price", "qty", "basis"}, "filled_facts": {"material.grade": {"value", "reason"}}}
全体のルールを変えた時: config/estimate_rules.yaml(加工チャージ・販売係数)か config/corrections.yaml(補正)を書き換え、
  rule_version を上げて docs/見積ルール.md に1行残し、全部を再計算する。
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Optional

import yaml

from . import ai_names
from .estimate import Estimator, _g
from .paths import CONFIG, DATA

RULES = CONFIG / "estimate_rules.yaml"
CORR = CONFIG / "corrections.yaml"
HISTORY_DOC = DATA / "docs" / "見積ルール.md"
RATE_LABEL = {"LATHE": "旋盤", "SHEET": "板金切り抜き", "BEND": "曲げ", "WELD": "溶接", "MILL": "フライス", "MACHINING": "マシニング",
              "MACHINING5": "5軸", "GRIND": "研削", "WEDM": "ワイヤー", "EDM": "放電", "RESIN": "樹脂切削", "CUT": "切断",
              "DEBURR": "仕上げ・梱包", "ASSEMBLY": "組立", "LINING": "ライニング", "INSPECTION": "検査"}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _num(v) -> Optional[float]:
    if v in (None, ""):
        return None
    f = float(str(v).replace(",", "").replace("¥", "").replace("円", ""))
    return int(f) if f.is_integer() else f


def _keep_out(rec: dict, adjust: dict) -> dict:
    """外注だけの粗利率は「原価」の欄で決める。解析結果の画面はこの値を送って来ないので、今の値を残す(2026-12-25)"""
    mo = ((rec.get("adjust") or {}).get("rule_overrides") or {}).get("margin_rate_out")
    return adjust if mo in (None, "") else {**adjust, "rule_overrides": {"margin_rate_out": mo, **(adjust.get("rule_overrides") or {})}}


def view(est: Estimator, rec: dict, adjust: Optional[dict] = None) -> dict:
    """画面に出す内訳。adjust を渡すと、保存せずにその調整で計算した結果(プレビュー)。"""
    r = dict(rec)
    if adjust is not None:                     # 画面で直していない調整(この図面の1か所の分・ロックなど)は残す(2026-12-21)
        adjust = _keep_out(rec, adjust)
        r["adjust"] = {**{k: v for k, v in (rec.get("adjust") or {}).items() if k not in ADJ_KEYS}, **adjust}
    e = est.estimate(r)
    if e.get("status") == "SKIP":
        return {"skip": True, "estimate": e}
    from . import price_lock
    est = price_lock.estimator(est, r)             # ロック中の図面は、画面に出す全体の値もロックした時の物
    used = sorted({i["rate"] for i in e["machining"]["items"]})
    ov = (r.get("adjust") or {}).get("rule_overrides") or {}
    rates = [{"code": c, "label": RATE_LABEL.get(c, c), "global": est.rules["charge_rates"].get(c),
              "drawing": (ov.get("charge_rates") or {}).get(c)} for c in used]
    corr = est.corrections(r)
    keys = {"customer": _g(r, "header", "customer"), "process": r.get("process_main"), "material": _g(r, "material", "grade")}
    sug = {}
    try:
        import json
        sp = DATA / "calibration" / "補正の提案.json"
        if sp.exists():
            d = json.loads(sp.read_text(encoding="utf-8"))
            sug = {"process": (d.get("by_process") or {}).get(keys["process"]), "global": d.get("global"), "made_at": d.get("made_at"), "n": d.get("n")}
    except (OSError, ValueError):
        pass
    from .store import _decided_and_buy
    res = _decided_and_buy({**r, "estimate": e})
    return {
        "rate_codes": [{"code": c, "label": RATE_LABEL.get(c, c), "yen": est.rules["charge_rates"][c]} for c in est.rules["charge_rates"]],
        "result": {k: res[k] for k in ("actual_cost", "actual_sell", "actual_margin", "acc_cost", "acc_sell")},
        "margin_rate": e.get("margin_rate"),
        "estimate": e, "partial": __import__("quote.partial", fromlist=["x"]).view(est, r), "shops": [] if (e.get("partial") or {}) else __import__("quote.corr_book", fromlist=["x"]).shop_quotes(est.corr or {}, e), "adjust": r.get("adjust") or {}, "rates": rates, "suggest": sug,
        "sell_factor": {"global": est.rules["sell_factor"], "drawing": ov.get("sell_factor")},
        "margin": {"global": (est.corr or {}).get("margin_rate"), "drawing": ov.get("margin_rate")},
        "corrections": {**corr, "keys": keys}, "rule_version": est.rules["rule_version"],
        "sourcing": r.get("sourcing") or {"candidates": []}, "ai_estimate": ai_names.mask_rec(r).get("ai_estimate"),
        "actual": r.get("actual"), "history": ai_names.mask_edits((r.get("adjust_history") or [])[-20:][::-1]),
    }


ADJ_KEYS = ("rule_overrides", "minutes", "extra_items", "material_yen", "drawing_factor", "decided", "remark", "note", "override_unit_price")


def clean_adjust(a: dict) -> dict:
    """画面から来た調整を、JSON に入れる形に整える(空は消す)。"""
    out: dict = {}
    ro = a.get("rule_overrides") or {}
    cr = {k: _num(v) for k, v in (ro.get("charge_rates") or {}).items() if _num(v) is not None}
    ro2 = {**({"charge_rates": cr} if cr else {}), **({"sell_factor": _num(ro["sell_factor"])} if _num(ro.get("sell_factor")) else {}),
           **({k: _num(ro[k]) for k in ("margin_rate", "margin_rate_out") if _num(ro.get(k)) is not None})}
    if ro2:
        out["rule_overrides"] = ro2
    mins = {k: _num(v) for k, v in (a.get("minutes") or {}).items() if _num(v) is not None}
    if mins:
        out["minutes"] = mins
    ex = [{"name": (x.get("name") or "").strip() or "追加工程", "kind": "lot" if x.get("kind") == "lot" else "part",
           "rate": x.get("rate") or None, "minutes": _num(x.get("minutes"))}
          for x in (a.get("extra_items") or []) if _num(x.get("minutes")) is not None]
    if ex:
        out["extra_items"] = ex
    if _num(a.get("material_yen")) is not None:
        out["material_yen"] = _num(a["material_yen"])
    out["drawing_factor"] = _num(a.get("drawing_factor")) or 1.0
    d = a.get("decided") or {}
    if _num(d.get("cost")) is not None or _num(d.get("unit_price")) is not None:
        out["decided"] = {"cost": _num(d.get("cost")), "unit_price": _num(d.get("unit_price")), "qty": _num(d.get("qty")),
                          "note": d.get("note") or None, "at": d.get("at") or _now(), "by": d.get("by") or "user"}
    for k in ("remark", "note", "override_unit_price"):
        if a.get(k) not in (None, ""):
            out[k] = a[k]
    return out


def save_drawing(rec: dict, adjust: dict, sourcing: Optional[dict], note: Optional[str], by: str = "user") -> list[str]:
    """この図面だけの調整・決定値・仕入れ先候補を保存。変わった項目名を返す(履歴に残す)。"""
    old = rec.get("adjust") or {}
    new = {**{k: v for k, v in old.items() if k not in ADJ_KEYS}, **_keep_out(rec, clean_adjust(adjust))}
    changed = sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k) and k in ADJ_KEYS)
    if sourcing is not None:
        cands = [{**c, "at": c.get("at") or _now(), "quote_yen": _num(c.get("quote_yen"))}
                 for c in (sourcing.get("candidates") or []) if (c.get("supplier") or "").strip()]
        if cands != ((rec.get("sourcing") or {}).get("candidates") or []):
            changed.append("sourcing")
        rec["sourcing"] = {**(rec.get("sourcing") or {}), "candidates": cands}
    rec["adjust"] = new
    if changed:
        rec.setdefault("adjust_history", []).append({"at": _now(), "by": by, "fields": changed,
                                                     "old": {k: old.get(k) for k in changed if k != "sourcing"},
                                                     "new": {k: new.get(k) for k in changed if k != "sourcing"}, "note": note})
    return changed


def save_actual(rec: dict, res: Optional[dict]) -> list[str]:
    """実績原価・実績売価(1個あたり)を actual(v2)に入れる。ほかの実績(買値の内訳・タグ等)は残す。"""
    if res is None:
        return []
    a = dict(rec.get("actual") or {})
    a.setdefault("version", 2)
    sell = dict(a.get("sell") or {})
    old = (a.get("cost_unit"), sell.get("unit_price"), sell.get("qty"), sell.get("date"), a.get("note"))
    a["cost_unit"] = _num(res.get("cost"))
    sell.update({"unit_price": _num(res.get("sell")), "qty": _num(res.get("qty")) or sell.get("qty"), "date": res.get("date") or sell.get("date")})
    a["sell"] = sell
    if res.get("note") is not None:
        a["note"] = res.get("note") or None
    new = (a.get("cost_unit"), sell.get("unit_price"), sell.get("qty"), sell.get("date"), a.get("note"))
    if old == new:
        return []
    a["entered_at"] = _now()
    if not a.get("cost_unit") and not sell.get("unit_price") and not (a.get("buy") or {}).get("lines"):
        rec.pop("actual", None)
    else:
        rec["actual"] = a
    return ["actual"]


# ---------------------------------------------------------------- 全体のルールを変える
def _bump(ver: str) -> str:
    m = re.match(r"^(.*?)(?:\.u(\d+))?$", ver)
    return f"{m.group(1)}.u{int(m.group(2) or 0) + 1}"


def save_global(changes: dict, note: Optional[str], by: str = "user") -> list[str]:
    """changes = {"charge_rates": {"MILL": 6000}, "sell_factor": 1.35,
                  "corrections": {"global": 1.0, "by_customer": {"客先A": 0.95}, "by_process": {...}, "by_material": {...}}}
    estimate_rules.yaml はコメントを残すため、該当の行だけ書き換える。"""
    done: list[str] = []
    text = RULES.read_text(encoding="utf-8")
    for code, v in (changes.get("charge_rates") or {}).items():
        v = _num(v)
        if v is None:
            continue
        pat = re.compile(rf"^(\s+{re.escape(code)}:\s*)(\d+(?:\.\d+)?)", re.M)
        if not pat.search(text):
            raise ValueError(f"加工チャージ {code} が estimate_rules.yaml に見つかりません")
        text, n = pat.subn(lambda m: m.group(1) + str(v), text, count=1)
        done.append(f"加工チャージ {RATE_LABEL.get(code, code)}({code}) → {v}円/時")
    if _num(changes.get("sell_factor")) is not None:
        v = _num(changes["sell_factor"])
        text = re.sub(r"^(sell_factor:\s*)([\d.]+)", lambda m: m.group(1) + f"{v:.2f}", text, count=1, flags=re.M)
        done.append(f"販売係数 → {v:.2f}")
    if done:
        old_ver = re.search(r'^rule_version:\s*"([^"]+)"', text, re.M).group(1)
        new_ver = _bump(old_ver)
        text = text.replace(f'rule_version: "{old_ver}"', f'rule_version: "{new_ver}"', 1)
        yaml.safe_load(text)                                      # 壊れていないか確かめてから書く
        RULES.write_text(text, encoding="utf-8")
        try:
            sep = "" if HISTORY_DOC.read_text(encoding="utf-8").endswith("\n") else "\n"
            with HISTORY_DOC.open("a", encoding="utf-8") as f:
                f.write(f"{sep}| {new_ver} | {datetime.now():%Y-%m-%d} | 見積アプリの訂正画面で{by}が変更: {' / '.join(done)}"
                        f"{' (' + note + ')' if note else ''} |\n")
        except OSError:
            pass
    corr = dict(changes.get("corrections") or {})
    if _num(changes.get("margin_rate")) is not None:
        corr["margin_rate"] = changes["margin_rate"]
    if corr:
        c = yaml.safe_load(CORR.read_text(encoding="utf-8")) if CORR.exists() else {}
        c = c or {}
        if _num(corr.get("margin_rate")) is not None:
            c["margin_rate"] = _num(corr["margin_rate"])
            done.append(f"売価の粗利率 → {c['margin_rate']:.0%}")
        if _num(corr.get("global")) is not None:
            c["global"] = _num(corr["global"])
            done.append(f"補正 全体 → {c['global']}")
        for grp in ("by_customer", "by_process", "by_material"):
            for k, v in (corr.get(grp) or {}).items():
                if not k:
                    continue
                c.setdefault(grp, {})
                if _num(v) in (None, 1, 1.0):
                    c[grp].pop(k, None)
                else:
                    c[grp][k] = _num(v)
                done.append(f"補正 {grp} {k} → {_num(v) or 1.0}")
        c["updated"] = datetime.now().date().isoformat()
        CORR.write_text("# 補正値(ユーザーが決める値)。アプリから保存。売価 = 原価×販売係数×global×by_customer×by_process×by_material×図面補正\n"
                        + yaml.safe_dump(c, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return done
