"""読み取りAIの手間を減らす道具(2026-11-19 ユーザー指示「アプリ側で出来ることを増やして、AIのやることを減らす」)。

    python 【6】DATA/run.py page  <ID>             今の値・再解析の指示・同じ案件の読み方・数量の手がかりを短く出す(15KBのJSONを読まなくてよい)
    python 【6】DATA/run.py zoom  <ID> <場所>...     図面の一部を PDF から高解像度で切り出す(PNGを拡大するよりはっきり読める)
    python 【6】DATA/run.py put   <ID> <事実.json> [--done]   AIが書いた事実だけを JSON に入れる(書いてよい項目だけ。--done で日時・モデル名・検査・後片付けもする)
    python 【6】DATA/run.py codes                    正規のコード値の早見表(config を grep しなくてよい)

AIが Get-Date・run.py check・_作業用の削除・JSONの読み書きの python を自分で作らなくて済むようにする。
"""
from __future__ import annotations

import json
import os
import re
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import store
from .paths import DONE, WORK
from .pdf_lock import PDF

FACT_KEYS = ("page_kind", "quote_target", "skip_reason", "document", "header", "purchased", "material", "surface",
             "heat_treatment", "dimensions", "features", "process_main", "precision_class", "quality", "extraction",
             "ai_estimate", "source", "materials")
SUB_ALLOWED = {"source": {"rotation"}, "quality": {"review_reasons", "confidence_overall"},
               "extraction": {"status", "evidence", "notes", "reanalyze"}}
ZOOM_MAX_PX = 1600          # 多くのモデルは長い辺 1500〜1600px に縮めて見るので、それに合わせる
ZOOM_MAX_SCALE = 4.0        # PNG(150dpi)の4倍 = 600dpi まで
PRESETS = {                 # 割合(左, 上, 右, 下)。図面の表題欄はたいてい右下
    "title": (0.50, 0.62, 1.0, 1.0),
    "tl": (0.0, 0.0, 0.55, 0.55), "tr": (0.45, 0.0, 1.0, 0.55),
    "bl": (0.0, 0.45, 0.55, 1.0), "br": (0.45, 0.45, 1.0, 1.0),
    "top": (0.0, 0.0, 1.0, 0.5), "bottom": (0.0, 0.5, 1.0, 1.0), "left": (0.0, 0.0, 0.5, 1.0), "right": (0.5, 0.0, 1.0, 1.0),
}


def _path(page_id: str) -> Path:
    page_id = Path(str(page_id)).name
    # 拡張子(.json など)だけ外す。ページ名の途中の「.」(例 案件001_3.AB12-…_p001)は名前の一部(2026-12-11 不具合修正)
    page_id = re.sub(r"(?:_facts)?\.(json|png|pdf|txt|md)$", "", page_id, flags=re.I)
    case = re.sub(r"_p\d+$", "", page_id)
    p = next((b / case / f"{page_id}.json" for b in (WORK, DONE) if (b / case / f"{page_id}.json").exists()), None) or store.find(page_id)
    if not p and case == page_id:                  # ページ番号(_p001)を書き忘れた時: そのフォルダが1ページだけなら、それ(2026-12-24)
        one = [q for b in (WORK, DONE) for q in (b / case).glob("*_p*.json")]
        p = one[0] if len(one) == 1 else None
    if not p:
        raise SystemExit(f"ページ {page_id} が見つかりません(【2】見積もり中・【3】見積もり済み)")
    return p


def _work_dir(p: Path) -> Path:
    w = p.parent / "_作業用"
    w.mkdir(exist_ok=True)
    return w


def _j(v) -> str:
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def _norm(s) -> str:
    return re.sub(r"[\s\-_‐－ー・()()]", "", unicodedata.normalize("NFKC", str(s or ""))).upper()


# ---------------------------------------------------------------- page
def page_info(page_id: str) -> str:
    p = _path(page_id)
    rec = store.load(p)
    src = rec.get("source") or {}
    ext = rec.get("extraction") or {}
    if user_skipped(rec):
        return SKIPPED.format(p.stem)
    if WORK in p.parents:
        _work_dir(p)                        # 事実ファイル・拡大画像を置く所を先に作っておく
    out = [f"# {p.stem}  状態: {ext.get('status')}  場所: {'【3】見積もり済み' if DONE in p.parents else '【2】見積もり中'}\\{p.parent.name}"]
    if (rec.get("provenance") or {}).get("server_id"):
        out.append(f"元の名前: {rec['provenance'].get('base_name')}(ページIDの末尾の _{rec['provenance']['server_id']} はアプリが付けた番号。図番・版数ではない)")
    png = p.with_suffix(".png")
    size = ""
    try:
        from PIL import Image
        with Image.open(png) as im:
            size = f"{im.width}x{im.height}px"
    except Exception:  # noqa: BLE001
        pass
    vec = _is_vector(p.with_suffix(".pdf"))
    out.append(f"画像: {png.relative_to(WORK.parent)} {size}(150dpi)  PDF: {'ベクター(zoom ではっきり読める)' if vec else ('画像のPDF' if vec is False else ('あり' if p.with_suffix('.pdf').exists() else 'なし'))}"
               f"  文字レイヤー: {src.get('text_layer_chars') or 0}字  向き: {src.get('rotation') or 0}")
    if DONE in p.parents:
        out.append("※【3】のページです。読む見本としてだけ使い、書かない")
    ra = ext.get("reanalyze") or {}
    if ra:
        out.append("## 再解析(一番優先: コメント → メモ)")
        if ra.get("comment"):
            out.append(f"- コメント: {ra['comment']}")
        for m in (ra.get("memos") or [])[:10]:
            out.append(f"- {m.get('kind') or 'メモ'}({m.get('field') or ''}): {m.get('text')}")
        if ra.get("filled_fields"):
            out.append(f"- 図面から埋める項目: {', '.join(map(str, ra['filled_fields']))}")
        out.append("- 終わったら extraction.reanalyze.answer に、どう反映したかを1〜3行")
    pr = rec.get("preread") or {}
    if pr.get("show"):                                  # 下読み(2026-12-18): アプリが OCR で表題欄から読んだ値
        it = [f"{'図番' if k == 'drawing_no' else '材質'} {pr[k]['value']}" for k in pr["show"] if pr.get(k)]
        out.append("## 下読み(アプリの OCR で表題欄を読んだ値。テストでは図番・材質とも正解率100%)")
        out.append("- " + " ・ ".join(it) + " … 図面と合っていれば、この値をそのまま使ってよい(図面の書き方どおり。読み直しは要らない)")
    pre = [e for e in rec.get("fact_edits") or [] if e.get("phase") == "before_ai"]
    if pre or ext.get("user_prefilled"):
        out.append("## 人が先に入れた値(それでも図面から読んだ値を書く。人の値はアプリが戻す)")
        for e in pre[:10]:
            out.append(f"- {e.get('field')}: {_j(e.get('value'))}")
    out.append("## 今の値(書いてある事実。null は未入力)")
    for k in ("page_kind", "quote_target", "header", "purchased", "material", "surface", "heat_treatment", "dimensions",
              "features", "process_main", "precision_class", "document"):
        v = rec.get(k)
        if v not in (None, {}, []):
            out.append(f"- {k}: {_j(v)}")
    q = rec.get("quality") or {}
    if q.get("review_reasons"):
        out.append(f"- quality.review_reasons: {_j(q['review_reasons'])}")
    if ext.get("evidence"):
        out.append(f"- extraction.evidence: {_j(ext['evidence'])[:600]}")
    out += _siblings(p, rec)
    out += _qty_hints(p, rec)
    txt = p.with_suffix(".txt")
    if txt.exists():
        t = re.sub(r"\s+", " ", txt.read_text(encoding="utf-8", errors="replace")).strip()
        if t:
            out.append(f"## 文字レイヤー(PDFの文字。図面の文字と同じ。{len(t)}字{'・先頭1500字' if len(t) > 1500 else ''})")
            out.append(t[:1500])
    out.append(f"## 事実ファイル: 【2】見積もり中\\{p.parent.name}\\_作業用\\{p.stem}_facts.json(書く項目だけ。run.py put で入れる)")
    return "\n".join(out)


def _is_vector(pdf: Path) -> Optional[bool]:
    if not pdf.exists():
        return None
    try:
        import fitz  # PyMuPDF
        with PDF, fitz.open(pdf) as d:
            pg = d[0]
            return bool(pg.get_drawings()) or bool(pg.get_text().strip())
    except Exception:  # noqa: BLE001
        return None


_CASE: dict = {}


def _case_pages(p: Path) -> list:
    """同じ案件の別ページ [(path, rec)](1回だけ読む)"""
    if p.parent.name not in _CASE:
        out = []
        for base in (WORK, DONE):
            for q in sorted((base / p.parent.name).glob("*_p*.json")):
                try:
                    out.append((q, store.load(q)))
                except (OSError, ValueError):
                    pass
        _CASE[p.parent.name] = out
    return [(q, r) for q, r in _CASE[p.parent.name] if q.stem != p.stem]


def _siblings(p: Path, rec: dict) -> list:
    """同じ案件の解析済み(同じ書式・同じ客先は同じように読む)。見本のJSONを開かなくてよいよう要点だけ"""
    rows = []
    for q, r in _case_pages(p):
        if (r.get("extraction") or {}).get("status") in (None, "TODO") or r.get("page_kind") not in ("drawing", "assembly_drawing"):
            continue
        h, m = r.get("header") or {}, r.get("material") or {}
        d = r.get("dimensions") or {}
        rows.append(f"- {q.stem[-4:]} {h.get('drawing_no') or ''} {h.get('part_name') or ''} | 客先 {h.get('customer') or '-'}"
                    f" | 材質 {m.get('grade_raw') or '-'}→{m.get('grade') or '-'} {m.get('supply_code') or '-'}"
                    f" | 表面 {(r.get('surface') or {}).get('code') or '-'} 熱 {(r.get('heat_treatment') or {}).get('code') or '-'}"
                    f" | {r.get('process_main') or '-'} {r.get('precision_class') or '-'} | 寸法 {d.get('finished_sizes') or '-'}"
                    f" | 数量 {h.get('quantity')}({h.get('quantity_source') or '出所なし'})")
        if len(rows) >= 5:
            break
    return (["## 同じ案件の解析済み(同じ書式・同じ客先は同じように読む。見本JSONは開かなくてよい)"] + rows) if rows else []


def _qty_hints(p: Path, rec: dict) -> list:
    """数量の手がかり: 同じ案件の部品リスト(document.parts_list)に、この図番の行があるか。文字レイヤーに数量の表がありそうなページ"""
    dn = _norm((rec.get("header") or {}).get("drawing_no"))
    hits, lists, texts = [], [], []
    for q, r in _case_pages(p):
        pl = (r.get("document") or {}).get("parts_list") or []
        if pl:
            lists.append(f"{q.stem[-4:]}({len(pl)}行)")
            for row in pl:
                pn = _norm(row.get("part_no")) if isinstance(row, dict) else ""
                if dn and pn and (dn in pn or pn in dn):
                    hits.append(f"- {q.stem[-4:]} の部品リスト: {_j(row)}")
        t = q.with_suffix(".txt")
        if t.exists():
            s = t.read_text(encoding="utf-8", errors="replace")
            if re.search(r"数量|個数|QTY|Q'TY|台数", s, re.I) and (not dn or dn in _norm(s)):
                texts.append(q.stem[-4:])
    out = []
    if hits or lists or texts:
        out.append("## 数量の手がかり(同じ案件)")
        out += hits[:5]
        if lists and not hits:
            out.append(f"- 部品リストを書き写したページ: {', '.join(lists[:6])}(この図番の行は見つからず)")
        if texts:
            out.append(f"- 文字レイヤーに数量の表がありそうなページ: {', '.join(texts[:6])}(その .txt を先に見る)")
    return out


# ---------------------------------------------------------------- zoom
def zoom(page_id: str, specs: list, rot: Optional[int] = None) -> list:
    """図面の一部を切り出して <フォルダ>/_作業用/<ID>_<名前>.png に保存し、その場所を返す。
    specs: プリセット名(title tl tr bl br top bottom left right)か、PNG の座標「x0,y0,x1,y1」(150dpi の画像の px)"""
    p = _path(page_id)
    rec = store.load(p)
    if rot is None:
        rot = int((rec.get("source") or {}).get("rotation") or 0)
    from PIL import Image
    png = p.with_suffix(".png")
    with Image.open(png) as im:
        W, H = im.size
    w = _work_dir(p)
    pdf = p.with_suffix(".pdf")
    doc = None
    try:
        import fitz
        doc = fitz.open(pdf) if pdf.exists() else None
    except Exception:  # noqa: BLE001
        doc = None
    out = []
    for i, s in enumerate(specs[:6]):
        s = str(s).strip().lower()
        if s in PRESETS:
            a = PRESETS[s]
            box, name = (a[0] * W, a[1] * H, a[2] * W, a[3] * H), s
        else:
            try:
                box = tuple(float(x) for x in re.split(r"[,\s]+", s) if x)
                assert len(box) == 4
            except (ValueError, AssertionError):
                out.append(f"NG 「{s}」: title/tl/tr/bl/br/top/bottom/left/right か x0,y0,x1,y1(PNGの座標)で")
                continue
            name = "z" + "_".join(str(int(v)) for v in box)
        x0, y0, x1, y1 = max(0, min(box[0], box[2])), max(0, min(box[1], box[3])), min(W, max(box[0], box[2])), min(H, max(box[1], box[3]))
        if x1 - x0 < 8 or y1 - y0 < 8:
            out.append(f"NG 「{s}」: 範囲が小さすぎます")
            continue
        sc = max(1.0, min(ZOOM_MAX_SCALE, ZOOM_MAX_PX / max(x1 - x0, y1 - y0)))
        dest = w / f"{p.stem}_{name}.png"
        if doc is not None:
            pg = doc[0]
            r = pg.rect
            clip = fitz.Rect(r.x0 + x0 * r.width / W, r.y0 + y0 * r.height / H, r.x0 + x1 * r.width / W, r.y0 + y1 * r.height / H)
            pix = pg.get_pixmap(dpi=int(150 * sc), clip=clip)
            img = Image.frombytes("RGB" if pix.n < 4 else "RGBA", (pix.width, pix.height), pix.samples)
        else:
            with Image.open(png) as im:
                img = im.crop((int(x0), int(y0), int(x1), int(y1)))
                img = img.resize((int(img.width * sc), int(img.height * sc)), Image.LANCZOS)
        if rot in (90, 180, 270):
            img = img.rotate(-rot, expand=True)       # 時計回りに rot 度回して読める向きにする
        img.save(dest)
        out.append(f"{dest.relative_to(WORK.parent)}  ({img.width}x{img.height}px・{int(150 * sc)}dpi相当)")
    if doc is not None:
        doc.close()
    return out


# ---------------------------------------------------------------- put
def _merge(rec: dict, facts: dict) -> list:
    """書いてよい項目だけを入れる。dict は1段目の項目ごとに上書き(書いていない項目は今のまま)、一覧は丸ごと置き換え"""
    skipped = []
    for k, v in facts.items():
        if k not in FACT_KEYS:
            skipped.append(k)
            continue
        if k == "materials":                         # 材料が2つ以上の図面(溶接品など)
            if rec.get("materials_by") == "人":
                skipped.append("materials(人が決めた値を使います)")
            else:
                from . import multi, partial
                before = multi.parts(rec)
                rec["materials"] = multi.clean(v)[0]
                partial.after_materials(rec, before)
            continue
        if isinstance(v, dict) and k not in ("document", "ai_estimate", "purchased"):
            cur = rec.get(k) if isinstance(rec.get(k), dict) else {}
            allow = SUB_ALLOWED.get(k)
            for kk, vv in v.items():
                if allow and kk not in allow:
                    skipped.append(f"{k}.{kk}")
                    continue
                if k == "extraction" and kk == "reanalyze":
                    if isinstance(vv, dict) and "answer" in vv and isinstance(cur.get("reanalyze"), dict):   # 再解析の時だけ
                        cur["reanalyze"]["answer"] = vv["answer"]
                    continue
                if k == "features" and isinstance(vv, dict) and isinstance(cur.get(kk), dict):
                    cur[kk] = {**cur[kk], **vv}
                else:
                    cur[kk] = vv
            rec[k] = cur
        else:
            rec[k] = v
    return skipped


def _fix_codes(rec: dict) -> list:
    """よくある書き違いをアプリが直す(raw からコードを引く・別名を正規名に)。直した所を返す"""
    from .normalize import Catalog, _AliasIndex
    cat = Catalog()
    done = []
    m = rec.get("material") or {}
    if m and ((m.get("grade") and cat.base_price(m["grade"]) is None) or (not m.get("grade") and m.get("grade_raw"))):
        g = cat.grade(m.get("grade") or "").code or cat.grade(m.get("grade_raw") or "").code
        if g and g != m.get("grade"):
            done.append(f"material.grade {m.get('grade')} → {g}")
            m["grade"] = g
    if m.get("supply_code") and m["supply_code"] not in cat.supply_by_code:
        s = cat.supply_form(m["supply_code"]).code
        if s:
            done.append(f"material.supply_code {m['supply_code']} → {s}")
            m["supply_code"] = s
    none_raw = lambda x: re.fullmatch(r"[\s\-―－ー—–‐]*|なし|無し|指示なし", str(x or "").strip() or "-") is not None   # noqa: E731
    sc = {x["code"] for x in cat.processes["surface_treatments"]}
    su = rec.get("surface")
    if isinstance(su, dict) and su.get("raw") is not None and su.get("code") not in sc:
        c = "NONE" if none_raw(su.get("raw")) else cat.surface(su.get("code") or "").code or cat.surface(su.get("raw")).code
        if c:
            done.append(f"surface.code {su.get('code')} → {c}")
            su["code"] = c
    hts = cat.processes.get("heat_treatments", [])
    ht = rec.get("heat_treatment")
    if isinstance(ht, dict) and ht.get("raw") is not None and ht.get("code") not in {x["code"] for x in hts}:
        idx = _AliasIndex([(x["code"], x["label"], x.get("aliases", [])) for x in hts])
        c = "NONE" if none_raw(ht.get("raw")) else idx.find(ht.get("code") or "").code or idx.find(ht.get("raw")).code
        if c:
            done.append(f"heat_treatment.code {ht.get('code')} → {c}")
            ht["code"] = c
    if rec.get("process_main") in ("sheet_weld", "assembly", "other", "fabrication") and rec.get("materials_by") != "人":
        from .multi import is_machined_weld                   # パイプ・丸棒・厚板を溶接した物は、板金溶接ではない(2026-12-24 ユーザー指示)
        fe, said = rec.get("features") or {}, json.dumps((rec.get("extraction") or {}).get("evidence") or {}, ensure_ascii=False)
        if is_machined_weld(rec) and not fe.get("bend_count") and (rec["process_main"] == "sheet_weld" or fe.get("weld_length_mm") or fe.get("weld_count") or "溶接" in said):
            done.append(f"process_main {rec['process_main']} → cut_weld(切削溶接。パイプ・丸棒・厚板の溶接のため)")
            rec["process_main"] = "cut_weld"
    d = rec.get("dimensions") or {}
    fs = d.get("finished_sizes")
    if isinstance(fs, list) and len(fs) == 3 and all(isinstance(x, (int, float)) for x in fs) and fs != sorted(fs):
        d["finished_sizes"] = sorted(fs)
        done.append("dimensions.finished_sizes を小さい順に")
    q = rec.get("quality") or {}
    rr = q.get("review_reasons")
    if isinstance(rr, str):
        q["review_reasons"] = [rr]
    elif isinstance(rr, list) and any(isinstance(x, list) for x in rr):
        q["review_reasons"] = [str(y) for x in rr for y in (x if isinstance(x, list) else [x])]
    return done


def user_skipped(rec: dict) -> bool:
    """人が解析の途中で SKIP にしたページか。AI の結果で見積対象に戻さない(2026-12-23: 解析中に SKIP しても、AI が書くと取り消されていた)"""
    ext = rec.get("extraction") or {}
    if ext.get("status") == "SKIP":
        return True
    last = next((h for h in reversed(rec.get("fact_edits") or []) if h.get("field") == "status"), None)
    return (ext.get("status") == "DONE" and rec.get("quote_target") is False and bool(last) and last.get("new") == "SKIP"
            and str(last.get("at") or "") > str(ext.get("at") or ""))      # AI が1回書いた後の手直しの間に SKIP された


SKIPPED = "NG {} はユーザーが SKIP(見積しない)にしました。読まなくてよいので、書かずに次のページへ進んでください"


def put(page_id: str, facts_file: str, done: bool = False, by: Optional[str] = None) -> str:
    p = _path(page_id)
    if DONE in p.parents:
        return f"NG {p.stem} は【3】見積もり済みにあります。書けません(読み直しはアプリの「再解析」で【2】へ戻してから)"
    fp = Path(facts_file)
    if not fp.is_absolute() and not fp.exists():
        for base in (Path.cwd(), WORK.parent, p.parent, p.parent / "_作業用"):
            if (base / facts_file).exists():
                fp = base / facts_file
                break
    try:
        facts = json.loads(fp.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return f"NG 事実のファイルがありません: {facts_file}"
    except ValueError as ex:
        return f"NG 事実のファイルが JSON として読めません: {ex}(その所を直してもう一度)"
    if not isinstance(facts, dict):
        return "NG 事実のファイルは { … } の形で"
    facts = {k: v for k, v in facts.items() if k not in ("_done", "_by")}     # ファイルだけで進める時の印(下の collect_done)
    rec = store.load(p)
    if user_skipped(rec):
        _cleanup(p, fp)                            # 書かないので、このページの一時ファイルも片付ける
        return SKIPPED.format(p.stem)
    skipped = _merge(rec, facts)
    fixed = _fix_codes(rec)
    ext = rec.setdefault("extraction", {})
    if done or ext.get("status") == "DONE":
        ext["status"] = "DONE"
        ext["at"] = datetime.now().isoformat(timespec="seconds")
        ext["by"] = by or os.environ.get("QUOTE_AI_MODEL") or _last_model() or ext.get("by") or UNKNOWN_READER
        gr = guide_rev()
        if gr:
            ext["guide_rev"] = gr                  # どの版の手順書で読んだか(一覧の検索「rev:」で探せる。2026-11-20)
    store.save(p, rec)
    msg = [f"保存しました: {p.stem}(状態 {ext.get('status')})"]
    if skipped:
        msg.append(f"書けない項目なので入れませんでした: {', '.join(skipped)}")
    if fixed:
        msg.append("アプリが直しました: " + " / ".join(fixed))
    if ext.get("status") != "DONE":
        msg.append("途中の保存です(TODO のまま)。読み終えたら --done を付けてもう一度")
        return "\n".join(msg)
    from .validate import validate
    errs = validate(rec)
    if errs:
        msg.append("[NG] 直して、もう一度 put --done:")
        msg += [f"   - {e}" for e in errs]
        return "\n".join(msg)
    from .review import advice
    adv = advice(rec)
    if adv:                                   # NG ではないが、見積がずれる抜け。解析AIがその場で直せるように返す(2026-12-22)
        msg.append("[注意] 見積がずれる抜けがあります。図面に当てはまる物だけ、事実ファイルを直してもう一度 put --done(当てはまらなければそのまま次へ):")
        msg += [f"   - {a}" for a in adv]
    n = 0 if adv else _cleanup(p, fp)
    msg.append("検査 OK" + (f"。_作業用 の画像など {n} 個を片付けました" if n else "") + "。次のページへ")
    return "\n".join(msg)


# モデル名を渡さずに保存した時の名前(2026-12-22 ユーザー指示: 「AI」ではどのAIか分からないので、この名前にする)
UNKNOWN_READER = "靴屋の小人"


def _last_model() -> Optional[str]:
    """今動いている読み取りAIのモデル名(アプリの起動記録 logs/agent_runs.jsonl の最後)"""
    try:
        from .paths import LOGS
        lines = (LOGS / "agent_runs.jsonl").read_text(encoding="utf-8").strip().splitlines()
        r = json.loads(lines[-1]) if lines else {}
        return str(r.get("model")) if r.get("model") and not r.get("ended_at") else None
    except (OSError, ValueError):
        return None


def _cleanup(p: Path, facts_path: Optional[Path] = None) -> int:
    """そのページの一時ファイル(_作業用/<ID>_*)を消す。ほかのページの物は消さない"""
    w = p.parent / "_作業用"
    n = 0
    if w.exists():
        for f in w.glob(f"{p.stem}*"):
            try:
                f.unlink()
                n += 1
            except OSError:
                pass
    return n                                # _作業用 のフォルダ自体は残す(次のページの事実ファイルを置く。空のフォルダは残っても害はない)


_GUIDE = {"mt": None, "rev": None}


def guide_rev() -> Optional[str]:
    """見積もり依頼.md の「Rev: 2026-11-20a」の版(ファイルが変わった時だけ読み直す)"""
    f = Path(__file__).resolve().parents[2] / "見積もり依頼.md"
    try:
        mt = f.stat().st_mtime
        if _GUIDE["mt"] != mt:
            m = re.search(r"^Rev:\s*([0-9A-Za-z.\-]+)", f.read_text(encoding="utf-8")[:600], re.M)
            _GUIDE.update(mt=mt, rev=m.group(1) if m else None)
    except OSError:
        return None
    return _GUIDE["rev"]


# ---------------------------------------------------------------- ファイルだけで進める(2026-11-20)
# run.py を実行できないAI(例: 別のPCや Claude のアプリから NAS のファイルだけ読み書きする)向け。
# アプリが「page の出力」「コード早見表」「解析待ちの順番」をファイルにしておき、
# AI が事実ファイルに "_done": true を入れて保存したら、アプリが代わりに put --done を実行する。
QUEUE_FILE = "todo_queue.txt"
PREP_N = 10                 # page の出力を先に作っておくページ数(解析待ちの先頭から)
_SEEN_FACTS: dict = {}      # 事実ファイル → 最後に処理した更新時刻(同じ物を何度も検査しない)


def prepare_files(n: int = PREP_N, ids: Optional[list] = None) -> dict:
    """.cache/todo_queue.txt(解析待ちの順番)・.cache/codes.md・解析待ちの先頭 n ページの _作業用/<ID>_page.md を書く"""
    from .paths import CACHE
    CACHE.mkdir(parents=True, exist_ok=True)
    if ids is None:
        ids = store.todo_pages()
        store.write_todo_queue(ids)
    else:
        n = len(ids)
    try:
        cf = CACHE / "codes.md"
        from .paths import CONFIG                  # コードや設定が変わったら作り直す(古い早見表に新しい加工種別が無かった。2026-12-24)
        src = [Path(__file__), Path(__file__).with_name("estimate.py"), Path(__file__).with_name("validate.py"), *CONFIG.glob("*.yaml")]
        if not cf.exists() or time.time() - cf.stat().st_mtime > 6 * 3600 or max(x.stat().st_mtime for x in src) > cf.stat().st_mtime:
            cf.write_text(codes() + "\n", encoding="utf-8")
    except Exception as ex:  # noqa: BLE001
        print(f"コード早見表を書けませんでした: {ex}")
    made = 0
    for i in ids[:n]:
        try:
            p = _path(i)
            md = _work_dir(p) / f"{p.stem}_page.md"
            if md.exists() and md.stat().st_mtime >= p.stat().st_mtime:
                continue
            md.write_text(page_info(i) + "\n", encoding="utf-8")
            made += 1
        except (Exception, SystemExit) as ex:  # noqa: BLE001
            print(f"{i} の page を書けませんでした: {ex}")
    return {"queue": len(ids), "made": made}


def collect_done() -> list:
    """【2】の _作業用/<ID>_facts.json で "_done": true の物に put --done をする。NG なら <ID>_put結果.md に文を残す"""
    out = []
    for fp in sorted(WORK.glob("*/_作業用/*_facts.json")):
        try:
            mt = fp.stat().st_mtime
            if _SEEN_FACTS.get(str(fp)) == mt:
                continue
            facts = json.loads(fp.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue                        # 書きかけ・壊れている物は次の回に
        if not isinstance(facts, dict) or facts.get("_done") is not True:
            continue
        _SEEN_FACTS[str(fp)] = mt
        pid = fp.name[: -len("_facts.json")]
        try:
            r = put(pid, str(fp), done=True, by=str(facts.get("_by") or "") or None)
        except (Exception, SystemExit) as ex:  # noqa: BLE001
            r = f"NG アプリが put できませんでした: {ex}"
        ok = "検査 OK" in r
        if not ok:
            try:                            # NG のまま【3】へ移らないように TODO に戻す(直して "_done" を付け直せば、また検査する)
                pp = _path(pid)
                rec = store.load(pp)
                if (rec.get("extraction") or {}).get("status") == "DONE":
                    rec["extraction"]["status"] = "TODO"
                    store.save(pp, rec)
            except (Exception, SystemExit):  # noqa: BLE001
                pass
            try:
                (fp.parent / f"{pid}_put結果.md").write_text(
                    f"# {pid} の put --done の結果({datetime.now():%Y-%m-%d %H:%M})\n{r}\n\n直したら、事実ファイルにもう一度 \"_done\": true を入れて保存する\n",
                    encoding="utf-8")
            except OSError:
                pass
        out.append((pid, ok, r))
        print(f"解析AI(ファイル): {pid} {'検査 OK' if ok else 'NG'}" + ("" if ok else " → " + r.splitlines()[-1][:120]))
    return out


# ---------------------------------------------------------------- codes
def codes() -> str:
    """正規のコード値の早見表"""
    import yaml
    from .normalize import Catalog
    from .paths import CONFIG
    from .validate import HOLE_KINDS, PAGE_KINDS, PRECISION, PROCESS
    cat = Catalog()
    o = ["# コード早見表(この値だけを使う。生の表記は *_raw に)"]
    al = cat.materials.get("aliases") or {}
    o.append("## material.grade(→ 別名)")
    def _al(g):
        x = [str(a) for a in al.get(g, []) if str(a) != g][:4]
        return f"{g}({','.join(x)})" if x else str(g)
    o.append(" / ".join(_al(g) for g in cat.materials.get("materials", {})))
    o.append("## material.supply_code")
    o.append(" / ".join(f"{f['code']}={f.get('label')}" for f in cat.supply["forms"]))
    try:
        sd = (yaml.safe_load((CONFIG / "estimate_rules.yaml").read_text(encoding="utf-8")) or {}).get("supply_default") or {}
        o.append("迷ったら: " + " / ".join(f"{k}→{v}" for k, v in sd.items()))
    except Exception:  # noqa: BLE001
        pass
    try:
        st = (yaml.safe_load((CONFIG / "estimate_rules.yaml").read_text(encoding="utf-8")) or {}).get("stock") or {}
        if st.get("thickness_std_mm"):
            o.append("規格板厚(この厚みの板は6面加工しない): " + ", ".join(f"{x:g}" for x in st["thickness_std_mm"]))
    except Exception:  # noqa: BLE001
        pass
    o.append("## surface.code")
    o.append(" / ".join(f"{s['code']}={s.get('label')}" for s in cat.processes["surface_treatments"]))
    o.append("## heat_treatment.code")
    o.append(" / ".join(f"{s['code']}={s.get('label')}" for s in cat.processes.get("heat_treatments", [])))
    from .estimate import PROCESS_LABEL
    o.append("## process_main: " + " / ".join(f"{x}={PROCESS_LABEL.get(x, x)}" for x in sorted(PROCESS)) + "(溶接は 切削溶接 cut_weld か 板金溶接 sheet_weld。見分け方は 見積もり依頼.md 3.2d)")
    o.append(f"## precision_class: {' / '.join(sorted(x for x in PRECISION if x))}")
    o.append(f"## page_kind: {' / '.join(sorted(PAGE_KINDS))}")
    o.append(f"## features.holes[].kind: {' / '.join(sorted(HOLE_KINDS))}")
    return "\n".join(o)
