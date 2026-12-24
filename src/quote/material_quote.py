"""材料見積(ユーザー指示 2026-10-27)。

- 解析AIが図面ごとに、材料屋のカタログCSVから合う商品を選んで `material_candidates` に書く(見積もり依頼.md 2.6)。
- 人は図面詳細の「材料候補」タブで、使う候補・商品コード・加工コード・寸法・員数を直せる(`material_pick`。AIは触らない)。
- 「材料見積」ボタンで、材料屋の公式フォーマット(CSV・貼付けExcel)に合わせたファイルを【4】の「見積もり準備」に作る。
材料屋の設定は config/material_suppliers.yaml(材料屋を増やす時はそこに足すだけ)。

material_candidates の1つ(AIが書く):
  {"supplier": "hakudo", "status": "ok" | "none", "code": "152000", "name": "52S切板", "jis": "A5052P", "shape": "板",
   "process_code": "KP", "process_name": "六面フライス", "size": "10x100x100", "size_basis": "仕上がり" | "素材",
   "qty": 2, "reason": "材質A5052・板厚10 → 52S切板 10mm。公差±0.05なので白銅の六面フライスで仕上げ", "rank": 1}
  status=none の時は {"supplier": "hakudo", "status": "none", "reason": "…"}(表示は none_label = 白銅対象なし)
material_pick(人が直した値): {"hakudo": {"code": …, "process_code": …, "size": …, "qty": …, "note": …, "at": …}}
"""
from __future__ import annotations

import csv
import io
import re
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Optional

import yaml

from .paths import DATA


def config() -> dict:
    p = DATA / "config" / "material_suppliers.yaml"
    try:
        from . import fresh
        from .supplier_basic import overlay
        return overlay((fresh.yaml_load(p, often=True) or {}).get("suppliers") or {})
    except (OSError, yaml.YAMLError):
        return {}


def _qty(rec: dict) -> Optional[int]:
    q = (rec.get("header") or {}).get("quantity") or (rec.get("estimate") or {}).get("qty")
    try:
        return int(q) if q not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _drawing_qty(rec: dict) -> Optional[int]:
    """図面から読めた数量(人が入れた数量も)。無ければ None"""
    from .qty_requote import effective
    return effective(rec)                        # 数量を変えて「再見積もりしない」にした図面は、前の数量(2026-12-24)


def choice(rec: dict, supplier: str) -> dict:
    """その材料屋に頼む1行: 人の値(material_pick) > 薄板の決まり(シャーリング固定) > AIの1番目の候補 > アプリの当てはめ。無ければ {"status": "none"}
    員数は見積用の仮の数(config の export_qty = 10。人が変えた値があればそれ。一覧の員数とは別。2026-10-30)"""
    cfg = config().get(supplier) or {}
    cands = [c for c in rec.get("material_candidates") or [] if c.get("supplier") == supplier]
    ok = sorted([c for c in cands if c.get("status", "ok") == "ok"], key=lambda c: c.get("rank") or 99)
    pick = ((rec.get("material_pick") or {}).get(supplier)) or {}
    base = None
    if supplier == "hakudo" and not pick.get("code"):
        try:
            from . import material_auto
            base = material_auto.thin_plate(rec, cfg)
            if base is None and not ok:
                base = material_auto.fit(rec, cfg)
        except Exception:  # noqa: BLE001  当てはめの失敗で一覧・見積が止まらないように
            base = None
    if base is None:
        base = dict(ok[0]) if ok else {"supplier": supplier, "status": "none", "reason": (cands[0].get("reason") if cands else "候補なし(未解析)")}
    if pick:
        base.update({k: v for k, v in pick.items() if v not in (None, "")})
        if pick.get("code"):
            base["status"] = "ok"
            base.pop("auto", None)
        base["by"] = "人"
    pc = str(base.get("process_code") or "").strip().upper()      # 白銅の加工方法は半角英数字2桁(H は NG。2026-10-30)→ 別名に直す(H → DW)
    if pc:
        base["process_code"] = str(((cfg.get("auto") or {}).get("code_alias") or {}).get(pc, pc))
        if not pick.get("process_code") and len(str(base.get("size") or "").lower().replace("×", "x").split("x")) == 2:   # 人が選んだ加工は変えない     # 棒(径x長さ)は切断 CB を使わず KK(2026-10-30 ユーザー指示。CB は在庫なしになる)
            base["process_code"] = str(((cfg.get("auto") or {}).get("rod_process") or {}).get(base["process_code"], base["process_code"]))
    eq = cfg.get("export_qty")
    if pick.get("qty") in (None, ""):
        hq = _drawing_qty(rec) if cfg.get("qty_mode") == "drawing" else None      # 連携アカウントで「図面の数量」を選んだ時(2026-12-22)
        base["qty"] = hq or int(eq) if (hq or eq) else (base.get("qty") if base.get("qty") not in (None, "") else _qty(rec))
    if supplier == "hakudo" and not pick.get("code"):
        # 購入品(ミスミ等)も白銅の価格候補を取っておく(2026-11-11 ユーザー指示。材料費の初期値は購入品の価格)
        got = _got(rec, supplier, base)          # 取れた条件は覚えておく(2026-10-30 ユーザー指示)
        if got:
            from .qty_requote import wants
            if wants(rec, supplier) and pick.get("qty") in (None, ""):      # 数量を変えて「再見積もりする」: 取れた材料・加工・寸法のまま、新しい数量で
                got["qty"] = base["qty"]
            return got
        try:
            base = _rod_pick(rec, cfg, base)
        except Exception:  # noqa: BLE001
            pass
    return base


def _got(rec: dict, supplier: str, base: dict) -> Optional[dict]:
    """白銅の Web 見積で取れた条件(confirmed)があれば、その条件の1行。取れていなければ None"""
    web = (rec.get("material_quote_web") or {}).get(supplier) or {}
    k = web.get("confirmed") or ""
    it = (web.get("items") or {}).get(k) or {}
    parts = k.split("|")
    if not it.get("ok") or len(parts) != 4:
        return None
    code, pc, size, qty = parts
    try:
        q = int(float(qty))
    except ValueError:
        return None
    same = base.get("status") == "ok" and str(base.get("code")) == code
    return {**(base if same else {"supplier": supplier, "rank": 1}), "status": "ok", "code": code, "process_code": pc, "size": size, "qty": q,
            "name": it.get("name") or (base.get("name") if same else None), "got": True,
            "reason": "白銅で取れた条件(アプリが覚えています。変える時は材料候補で直す)"}


def brief(err) -> str:
    """白銅の返事を短く(画面・ログ用)"""
    e = str(err or "")
    for code, txt in (("MSGS4871", "在庫なし"), ("MSGS4511", "ネット見積不可"), ("MSGS4512", "ネット見積不可"), ("MSGS4828", "ネット見積不可")):
        if code in e:
            return txt
    e = e.replace("金額が出ませんでした: ", "").replace("{{msg}}", "")
    return e[:40] + ("…" if len(e) > 40 else "")


def _match(grade: str, table: dict):
    """材質の表から一番長く一致する物を返す(キーは "塩ビ|PVC" のように | で別名)"""
    norm = lambda x: re.sub(r"[\s\-]", "", unicodedata.normalize("NFKC", str(x))).upper()   # noqa: E731
    g, best = norm(grade), None
    for k, v in (table or {}).items():
        for a in str(k).split("|"):
            if a and g.startswith(norm(a)) and (best is None or len(a) > best[0]):
                best = (len(a), v)
    return best[1] if best else None


CIRCLE_NAMES = {"ML": "円形レーザー", "ME": "円形ウォータージェット", "MM": "円形コンター", "MA": "円形旋盤", "MR": "円形ラクソー",
                "MK": "サークルフライス", "MJ": "円形溶断"}


def _circle(cfg: dict, grade: str, dm: dict, keep: dict) -> Optional[dict]:
    """太くて短い丸物(径50以上・長さ20以下)は、丸棒でなく切板から円形に切る(2026-11-16 ユーザー指示)。
    config の auto.circle_plate。当てはまらなければ None。1番目の円形加工で返し、残りの円形加工は alts(自動見積で順に試す)"""
    from . import material_auto
    c = (cfg.get("auto") or {}).get("circle_plate") or {}
    if not c or not dm.get("round") or not dm.get("dia") or not dm.get("len"):
        return None
    if dm["dia"] < float(c.get("min_dia") or 50) - 1e-9 or dm["len"] > float(c.get("max_len") or 20) + 1e-9:
        return None
    m = _match(grade, c.get("materials"))
    procs = [str(x) for x in (m or {}).get("processes") or []]
    if not m or not procs:
        return None
    t_need = dm["len"] + float(c.get("t_add") or 0)
    ts = sorted(float(x) for x in m.get("t") or [])
    t = next((x for x in ts if x >= t_need - 1e-9), None) if ts else float(material_auto._ceil(t_need))
    if t is None:
        return None
    size = f"{material_auto._num(t)}x{material_auto._ceil(dm['dia'] + float(c.get('d_add') or 0))}"
    code = str(m["code"])
    out = {**keep, "supplier": "hakudo", "status": "ok", "rank": 1, "code": code, "name": m.get("name"), "shape": "板",
           "process_code": procs[0], "process_name": CIRCLE_NAMES.get(procs[0], ""), "size": size, "size_basis": "素材", "auto": True, "circle": True,
           "alts": [{"code": code, "process_code": pc, "size": size, "name": m.get("name")} for pc in procs[1:]],
           "reason": f"太くて短い丸物(φ{material_auto._num(dm['dia'])}×{material_auto._num(dm['len'])})→ {code} {m.get('name') or ''} を"
                     f"{CIRCLE_NAMES.get(procs[0], procs[0])}で {size}(厚さx直径)。丸棒では取れないため。アプリが当てはめ"}
    return out


def note_fail(rec: dict, supplier: str, code, pc, size, qty, err, by: str = "自動") -> None:
    """白銅で取れなかった条件を、材料候補の下に出す履歴に残す(新しい順に10件。2026-11-16 ユーザー指示)"""
    web = rec.setdefault("material_quote_web", {}).setdefault(supplier, {})
    cond = f"{code} {pc} {size} ×{qty}"
    log = [x for x in web.get("fail_log") or [] if x.get("cond") != cond]
    log.insert(0, {"at": datetime.now().isoformat(timespec="seconds"), "cond": cond, "brief": brief(err), "by": by})
    web["fail_log"] = log[:10]


def _rod_pick(rec: dict, cfg: dict, base: dict) -> dict:
    """丸棒・板の決まった商品(_rod_pick_core)。太くて短い丸物は切板から円形(_circle)を先に試し、丸棒は最後の候補(alts)にする"""
    r = _rod_pick_core(rec, cfg, base)
    try:
        from . import material_auto
        dm = material_auto._dims(rec)
        grade = str((rec.get("material") or {}).get("grade") or "")
        ci = _circle(cfg, grade, dm, {k: v for k, v in base.items() if k in ("qty", "note")}) if grade else None
    except Exception:  # noqa: BLE001
        ci = None
    if not ci:
        return r
    if base.get("status") == "ok" and base.get("code"):
        from .hakudo_web import key
        items = (((rec.get("material_quote_web") or {}).get("hakudo") or {}).get("items")) or {}
        w = items.get(key(base.get("code"), base.get("process_code"), base.get("size"), base.get("qty")))
        if w and w.get("ok"):
            return base                       # 今の条件で取れている物はそのまま
    if r.get("status") == "ok" and r.get("code") and re.fullmatch(r"[A-Z0-9]{2}", str(r.get("process_code") or "")) and r.get("size"):
        ci["alts"].append({"code": str(r["code"]), "process_code": r["process_code"], "size": r["size"], "name": r.get("name")})   # 円形が全部だめなら丸棒
    return ci


def _rod_pick_core(rec: dict, cfg: dict, base: dict) -> dict:
    """材質ごとの決まった商品・加工(2026-10-30 ユーザー指示。成功率が上がる)。config の auto.rod_pick(丸棒)/ auto.plate_pick(板)。
    例: 丸棒 SUS303→303320 CB / A2017→117320 DW、板 S45C→401000 KP / POM→620000 CC。
    人が選んだ値・すでに今の条件で白銅の回答が取れている図面は変えない"""
    from . import material_auto
    a = cfg.get("auto") or {}
    dm = material_auto._dims(rec)
    mat = rec.get("material") or {}
    grade = str(mat.get("grade") or "")
    if not grade and re.search(r"PET", unicodedata.normalize("NFKC", str(mat.get("grade_raw") or "")), re.I):
        grade = "PET"                        # 材質コードが空でも、図面の材料欄に PET とあれば PET の決まり(2026-11-20 ユーザー指示)
    if not grade:
        return base
    hit = _match(grade, a.get("rod_pick") if dm["round"] else a.get("plate_pick"))
    if not hit:
        return base
    if base.get("status") == "ok" and base.get("code"):
        from .hakudo_web import key
        items = (((rec.get("material_quote_web") or {}).get("hakudo") or {}).get("items")) or {}
        w = items.get(key(base.get("code"), base.get("process_code"), base.get("size"), base.get("qty")))
        if w and w.get("ok"):
            return base                       # 今の条件で取れている物はそのまま
    ng = lambda why: {"supplier": "hakudo", "status": "none", "auto": True, "ng": True, "reason": why}   # noqa: E731   白銅で不可(理由を短く)
    if hit.get("ng"):
        return ng(str(hit["ng"]))
    code, pc = str(hit["code"]), str(hit.get("process") or "CB")
    bs = [material_auto._f(x) for x in str(base.get("size") or "").lower().replace("×", "x").split("x")]
    keep = {k: v for k, v in base.items() if k in ("qty", "note")}
    if not dm["round"]:
        sz = bs if base.get("status") == "ok" and len(bs) == 3 and all(bs) else dm["sizes"]   # AIの候補の寸法(切り代込み)があれば、それを元にする
        if len(sz) != 3 or not all(sz):
            return base
        sz = sorted(sz)
        if hit.get("max_t") and sz[0] > float(hit["max_t"]) + 1e-9:
            return ng(f"{grade} 板厚{material_auto._num(float(hit['max_t']))}超は白銅不可")
        if hit.get("min_size"):                # 小さい物は在庫なし → この寸法に上げる(SKD11 は10mm未満を10mm。2026-10-30)
            sz = [max(x, float(hit["min_size"])) for x in sz]
        size = "x".join(str(material_auto._ceil(x)) for x in sz)
        return {**keep, "supplier": "hakudo", "status": "ok", "rank": 1, "code": code, "name": hit.get("name"), "shape": "板",
                "process_code": pc, "process_name": hit.get("process_name") or "", "size": size, "size_basis": "素材", "auto": True,
                "reason": f"板 {grade} → {code} {hit.get('name') or ''} + {pc}(材質ごとの決まった商品・加工。アプリが当てはめ)"}
    if not dm["dia"] or not dm["len"]:
        return base
    d, ln = dm["dia"], dm["len"]
    if base.get("status") == "ok" and len(bs) == 2 and all(bs):
        d, ln = max(d, bs[0]), bs[1]
    d = max(d, float(a.get("retry_min_size") or 0))   # 径10mm未満は10mmで(2026-10-30 ユーザー指示)
    ds = sorted({x for x in (material_auto._f(r.get("板厚_または_直径_mm")) for r in material_auto._catalog(cfg) if r.get("商品コード") == code) if x}
                | {float(x) for x in hit.get("sizes") or []})
    dsel = next((x for x in ds if x >= d - 1e-9), None) if ds else float(material_auto._ceil(d))
    if dsel is None:
        return ng(f"{grade} φ{material_auto._num(d)}は白銅の在庫径を超える") if ds else base
    return {**keep, "supplier": "hakudo", "status": "ok", "rank": 1, "code": code,
            "name": hit.get("name"), "shape": "棒", "process_code": pc, "process_name": hit.get("process_name") or "切断",
            "size": f"{material_auto._num(dsel)}x{material_auto._ceil(ln)}", "size_basis": "素材", "auto": True,
            "reason": f"丸棒 {grade} 径{material_auto._num(d)} → {code} {hit.get('name') or ''} φ{material_auto._num(dsel)} + {pc}(材質ごとの決まった商品・加工。アプリが当てはめ)"}


def _vars(rec: dict, ch: dict, company: dict) -> dict:
    h = rec.get("header") or {}
    note = " ".join(x for x in (h.get("drawing_no") or "", ch.get("note") or "") if x).strip()
    return {"staff_name": company.get("staff_name") or "", "code": ch.get("code") or "", "process_code": ch.get("process_code") or "",
            "size": ch.get("size") or "", "qty": ch.get("qty") if ch.get("qty") is not None else "", "note": note[:40],
            "drawing_no": h.get("drawing_no") or "", "part_name": h.get("part_name") or ""}


def _fill(fmt: dict, v: dict) -> dict:
    return {col: str(t).format(**v) for col, t in (fmt or {}).items()}


def _header_csv(path: Path, enc: str) -> list:
    with open(path, encoding=enc, newline="") as f:
        return next(csv.reader(f))


def export(recs: list, supplier: str, out_dir: Path, company: Optional[dict] = None) -> dict:
    """材料見積のファイルを作る。戻り値 {files, rows, skipped:[{id, drawing_no, reason}]}"""
    cfg = config().get(supplier)
    if not cfg:
        raise ValueError(f"材料屋の設定がありません: {supplier}(config/material_suppliers.yaml)")
    company = company or {}
    rows, skipped = [], []
    eq = cfg.get("export_qty")                 # 材料見積準備の員数をどんな材料でも決まった数にする(白銅は10。2026-10-30 ユーザー指示)
    for rec in recs:
        ch = choice(rec, supplier)
        if eq and ch.get("status") == "ok" and cfg.get("qty_mode") != "drawing":
            ch = {**ch, "qty": int(eq)}
        dn = (rec.get("header") or {}).get("drawing_no") or rec.get("id")
        if ch.get("status") != "ok" or not ch.get("code"):
            skipped.append({"id": rec.get("id"), "drawing_no": dn, "reason": cfg.get("none_label", "対象なし") + (f"({ch.get('reason')})" if ch.get("reason") else "")})
            continue
        if not re.fullmatch(r"[A-Z0-9]{2}", str(ch.get("process_code") or "")):
            skipped.append({"id": rec.get("id"), "drawing_no": dn, "reason": f"加工方法「{ch.get('process_code') or ''}」が半角英数字2桁でない(図面詳細の材料候補で直してください)"})
            continue
        miss = [k for k, lab in (("size", "寸法"), ("qty", "員数")) if ch.get(k) in (None, "")]
        if miss:
            skipped.append({"id": rec.get("id"), "drawing_no": dn, "reason": "・".join({"size": "寸法", "qty": "員数"}[m] for m in miss) + "が空"})
            continue
        rows.append(_vars(rec, ch, company))
    out_dir.mkdir(parents=True, exist_ok=True)
    from .server_id import sid                       # 名前の末尾にサーバーの番号(2026-12-23)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    files = []
    # 材料屋の取り込みは1ファイル50件まで(白銅。2026-10-29)。超える時はファイルを分ける(_1of3 など)
    per = max(1, int(cfg.get("max_rows_per_file") or 50))
    chunks = [rows[i:i + per] for i in range(0, len(rows), per)]
    for k, part in enumerate(chunks, start=1):
        tag = f"_{k}of{len(chunks)}" if len(chunks) > 1 else ""
        for o in cfg.get("outputs") or []:
            tpl = DATA / o["template"]
            if o["type"] == "csv":
                enc = o.get("encoding") or "utf-8-sig"
                head = _header_csv(tpl, enc)
                buf = io.StringIO()
                w = csv.writer(buf, lineterminator="\r\n")
                w.writerow(head)
                for v in part:
                    f = _fill(o.get("fill"), v)
                    w.writerow([f.get(c, "") for c in head])
                p = out_dir / f"{stamp}_{cfg.get('name', supplier)}_材料見積{tag}_{len(part)}件_{sid()}.csv"
                p.write_bytes(buf.getvalue().encode(enc, errors="replace"))
                files.append(p)
            elif o["type"] == "xlsx":
                import openpyxl
                wb = openpyxl.load_workbook(tpl)
                ws = wb.worksheets[0]
                head = [c.value for c in ws[1]]
                for i, v in enumerate(part, start=2):
                    f = _fill(o.get("fill"), v)
                    for j, col in enumerate(head, start=1):
                        if col in f:
                            val = f[col]
                            ws.cell(row=i, column=j, value=int(val) if col.startswith("員数") and str(val).isdigit() else val)
                p = out_dir / f"{stamp}_{cfg.get('name', supplier)}_材料見積{tag}_{len(part)}件_{sid()}.xlsx"
                wb.save(p)
                files.append(p)
    return {"files": [str(x) for x in files], "rows": len(rows), "skipped": skipped}


def set_pick(rec: dict, supplier: str, pick: dict) -> None:
    """図面詳細の「材料候補」で人が直した値。空の項目は消す(AIの候補に戻る)。全部空なら pick ごと消す"""
    clean = {k: (str(v).strip() if isinstance(v, str) else v) for k, v in (pick or {}).items()
             if k in ("code", "process_code", "size", "qty", "note", "rank") and v not in (None, "")}
    if "qty" in clean:
        clean["qty"] = int(float(clean["qty"]))
    if "size" in clean:
        clean["size"] = re.sub(r"\s*[×xX＊*]\s*", "x", clean["size"])
    mp = rec.setdefault("material_pick", {})
    if clean:
        mp[supplier] = {**clean, "at": datetime.now().isoformat(timespec="seconds")}
    else:
        mp.pop(supplier, None)
    if not mp:
        rec.pop("material_pick", None)


def view(rec: dict) -> dict:
    """図面詳細の「材料候補」タブ用: 材料屋ごとに AIの候補・人の値・使う1行"""
    from . import multi
    mv = multi.view(rec)
    if mv["multi"]:
        return {"_multi": mv}
    out = {"_multi": mv}
    for sup, cfg in config().items():
        out[sup] = {"name": cfg.get("name", sup), "none_label": cfg.get("none_label", "対象なし"),
                    "candidates": [c for c in rec.get("material_candidates") or [] if c.get("supplier") == sup],
                    "pick": (rec.get("material_pick") or {}).get(sup) or {}, "choice": choice(rec, sup),
                    "quotes": [q for q in rec.get("material_quotes") or [] if q.get("supplier") == sup],
                    "result": (rec.get("material_quote_result") or {}).get(sup),     # 材料屋の回答(見積もり確定 から取り込んだ単価。2026-10-29)
                    "web": ((rec.get("material_quote_web") or {}).get(sup) or {}).get("items") or {},   # Web見積(図面詳細の「白銅見積取得」)
                    "confirmed": ((rec.get("material_quote_web") or {}).get(sup) or {}).get("confirmed") or ""}   # 取得できた条件(画面で青。2026-10-30)
        from .estimate import material_quote_options, web_quote_for
        from .hakudo_web import key
        ch = out[sup]["choice"]
        out[sup]["web_choice"] = web_quote_for(rec, sup)
        out[sup]["auto_fail"] = ((rec.get("material_quote_web") or {}).get(sup) or {}).get("auto_fail")   # 自動見積で取れなかった時の理由
        out[sup]["fail_log"] = ((rec.get("material_quote_web") or {}).get(sup) or {}).get("fail_log") or []   # 取れなかった履歴(新しい順5件。2026-11-16)
        out[sup]["use_off"] = (rec.get("adjust") or {}).get("material_source") == "calc"   # 「白銅の見積もりを反映させない」中(2026-11-02)
        out[sup]["quote_qty"] = ch.get("qty")                     # 見積用の員数(一覧の員数ではない)
        out[sup]["keys"] = [key(c.get("code"), c.get("process_code"), c.get("size"), ch.get("qty"))
                            if c.get("status", "ok") == "ok" else "" for c in out[sup]["candidates"]]
        out[sup]["choice_key"] = key(ch.get("code"), ch.get("process_code"), ch.get("size"), ch.get("qty")) if ch.get("status") == "ok" else ""
        out[sup]["best"] = next((o for o in material_quote_options(rec) if o.get("supplier") == sup), None)
    try:
        from . import shinx_auto
        out["shinx"] = shinx_auto.detail(rec)
    except Exception as ex:  # noqa: BLE001  シンクスの表示の失敗で、ほかの材料屋の欄が出なくならないように
        out["shinx"] = {"name": "シンクス", "shinx": True, "error": f"{type(ex).__name__}: {ex}", "candidates": []}
    try:
        from . import purchase
        pv = purchase.view(rec)
        if pv:                                     # 購入品の欄(材料候補のタブ。2026-11-02)
            out["purchase"] = {"name": "購入品", "purchase": pv, "candidates": [], "choice": {}, "pick": {}, "quotes": [],
                               "best": ({"yen": pv["got"]["unit_price"], "source": "Web"} if pv.get("got") else None)}
    except Exception:  # noqa: BLE001
        pass
    return out
