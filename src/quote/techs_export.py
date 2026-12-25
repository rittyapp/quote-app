"""「自動入力の準備」: 一覧でチェックした図面から、テックス入力自動化(簡易自動入力)用の JSON を作る。

ユーザー指示 2026-10-23:
  「見積書を作る」の横に「自動入力の準備」。チェックしたデータを「JSONの作り方」(簡易自動入力\\DATA\\docs) に沿って JSON にし、
  「補正値」の画面で決めた保存先に保存して、そのフォルダを開く。実行(テックス入力)はユーザーが行う。
JSON の形(簡易自動入力 docs/JSONの作り方.txt の「基本の形」):
  {"_作成": "...", "明細": [{"品番", "品名", "材質", "公差", "数量", "単位", "材料費単価", "加工費単価", "外注費単価", "処理費単価", "単価", "入数", "備考"}]}
  区分・状態は向こうで固定(製品・未受注)なので書かない。金額の列は画面が計算するので書かない。見積No は人が画面で入れる。
金額の対応(config/techs_export.yaml で変えられる):
  (2026-10-24 図面詳細の「原価」タブと同じ並び) 材料費単価 = 材料 / 加工費単価 = 加工 / 外注費単価 = 人が入れた外注費だけ(解析からは求めない)
  / 処理費単価 = 熱処理・表面処理(送料込み)。テックスの原価単価・金額はテックスが計算する
  人が決めた原価があれば優先(材料・処理はそのまま、残りを加工に)。単価(売) = 人が決めた売価 があればそれ、無ければ 見積売価
  公差 = 図面から読んだ dimensions.tolerance、無ければ 0.1 / 備考 = 「mill+アルマイト+焼入れ」のように加工+処理
"""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Optional

import yaml

from .paths import CONFIG, DATA

# テックス自動入力は【6】DATA の中(2026-12-20 NAS から統合。初期設定・GitHub の更新で一緒に入る)
TECHS_ROOT = DATA / "テックス自動入力"

CFG = CONFIG / "techs_export.yaml"
DEFAULT = {
    "output_dir": "",                 # 保存先。空 = 【6】DATA\\テックス自動入力\\入力フォルダ
    "open_folder": True,              # 保存したらフォルダを開く
    "unit": "個",
    "remark": "",                     # 備考(全角20字まで)。空なら書かない
    "tolerance": "",                  # 公差。空なら書かない(図面の精度から自動では決めない)
    "max_rows_per_file": 999,         # テックスの見積入力は999行まで(初期画面で見えるのが48行)。ユーザー 2026-10-23
    "machining_to": "加工費単価",      # 2026-10-24: 加工は加工費単価に固定(外注費単価は人が入れた外注費専用)。古い設定の値は使わない
    "tolerance_default": "0.1",       # 図面から公差が取れない時の公差(ユーザー 2026-10-23「無い場合は0.1を標準」)
    "auto_remark": True,              # 備考に「mill+アルマイト+焼入れ」のように加工と処理を書く
    "grade_map": {"POM": "ジュラコンPOM", "PTFE": "テフロン", "PC": "ポリカーボネート", "C3604": "快削真中"},
    # 向こうの一覧に無い材質の置き換え(上から順に、名前の頭が合えば)。ユーザー 2026-10-23
    "grade_prefix": [["SCM", "SCM440"], ["SUS", "SUS304"], ["SKD", "SKD11"], ["C", "快削真中"], ["A", "A7075"]],
    "materials_json": "",             # テックス入力の材質一覧(空なら 保存先の1つ上の DATA\config\materials.json)
    # 「自動入力」(2026-10-29): JSON はフォルダに置かずキャッシュで持ち、テックス入力の exe に直接渡す。全行済んだ時だけ済フォルダへ
    "exe": "",                        # 空 = 【6】DATA\\テックス自動入力\\DATA\\bin\\TechsInput\\TechsInput.exe(初期設定が作る)
    "done_dir": "",                   # 済フォルダ。空なら exe の場所から(テックス自動入力\済フォルダ)
}
# テックス入力の材質一覧(docs/JSONの作り方.txt。materials.json が読めない時の控え)
TECHS_MATERIALS = [("0001", "SS400"), ("0002", "S45C"), ("0003", "S55C"), ("0004", "SKロッド"), ("0005", "SK3"), ("0006", "SKD11"),
                   ("0007", "DC53"), ("0008", "NAK55"), ("0009", "SCM440"), ("0010", "SUJ2"), ("0011", "快削真中"), ("0012", "真中"),
                   ("0013", "砲金BC3"), ("0014", "砲金BC6"), ("0015", "S50C"), ("0016", "SKS3"), ("0020", "A5052"), ("0021", "A5056"),
                   ("0022", "A5083"), ("0023", "YH75"), ("0024", "A1070"), ("0025", "A2017"), ("0030", "SUS303"), ("0031", "SUS304"),
                   ("0032", "SUS316"), ("0033", "SUS316L"), ("0034", "SUS440"), ("0035", "SUS440C"), ("0040", "MCナイロン"),
                   ("0041", "ジュラコンPOM"), ("0042", "プラスチック"), ("0043", "ニューライト"), ("0044", "PEEK"), ("0045", "テフロン"),
                   ("0046", "ポリカーボネート"), ("0047", "ダンプラ"), ("0048", "A7075"), ("0049", "SPCC"), ("0050", "SUPRA")]
NAME_MAX = 15      # 品名 全角15字
REMARK_MAX = 20


def config() -> dict:
    c = yaml.safe_load(CFG.read_text(encoding="utf-8")) if CFG.exists() else {}
    out = {**DEFAULT, **(c or {})}
    out["grade_map"] = {**DEFAULT["grade_map"], **((c or {}).get("grade_map") or {})}
    # 空、または前の場所(NAS 等)が開けない時は【6】DATA の中のテックス自動入力を使う(2026-12-20)
    if not _exists(out.get("output_dir")):
        out["output_dir"] = str(TECHS_ROOT / "入力フォルダ")
    if not _exists(out.get("exe")):
        out["exe"] = str(TECHS_ROOT / "DATA" / "bin" / "TechsInput" / "TechsInput.exe")
    return out


def _exists(p) -> bool:
    p = str(p or "").strip().strip('"')
    if not p:
        return False
    try:
        return Path(p).exists()
    except OSError:
        return False


def save_config(patch: dict) -> dict:
    c = yaml.safe_load(CFG.read_text(encoding="utf-8")) if CFG.exists() else {}
    c = c or {}
    for k in ("output_dir", "open_folder", "unit", "remark", "tolerance", "machining_to", "tolerance_default", "materials_json", "exe", "done_dir"):
        if k in patch:
            v = patch[k]
            # この見積アプリの中のテックス自動入力(既定)なら書かない(フォルダごと動かしてもついていく。2026-12-20)
            if k == "exe" and str(v or "").strip() == str(TECHS_ROOT / "DATA" / "bin" / "TechsInput" / "TechsInput.exe"):
                v = ""
            if k == "output_dir" and str(v or "").strip() == str(TECHS_ROOT / "入力フォルダ"):
                v = ""
            c[k] = v
    CFG.write_text("# 「自動入力の準備」(テックス入力用 JSON)の設定。見積アプリの「補正値」画面から保存\n"
                   + yaml.safe_dump(c, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return config()


def _n(s: str) -> str:
    return unicodedata.normalize("NFKC", str(s or "")).upper().replace(" ", "")


def techs_materials(cfg: Optional[dict] = None) -> list[tuple[str, str]]:
    """テックス入力の材質一覧 [(番号, 名前)]。向こうの materials.json があればそれ(追加された材質も分かる)。"""
    cfg = cfg or config()
    cands = [cfg.get("materials_json")] + ([str(Path(cfg["output_dir"]).parent / "DATA" / "config" / "materials.json")] if cfg.get("output_dir") else [])
    for c in cands:
        try:
            if c and Path(c).exists():
                d = json.loads(Path(c).read_text(encoding="utf-8-sig"))
                lst = d.get("materials", d) if isinstance(d, dict) else d
                out = [(str(m["code"]), m["name"]) for m in lst if m.get("code") and m.get("name")]
                for m in lst:
                    for al in m.get("aliases") or []:
                        out.append((str(m["code"]), al))
                if out:
                    return out
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return list(TECHS_MATERIALS)


def material_image(cfg: Optional[dict] = None) -> Optional[Path]:
    """テックスの材料番号の一覧画像(保存先の1つ上の DATA\\docs\\作業指示 か DATA\\作業指示)。"""
    cfg = cfg or config()
    if not cfg.get("output_dir"):
        return None
    root = Path(cfg["output_dir"]).parent / "DATA"
    for c in (root / "docs" / "作業指示" / "材料番号をここから選択.png", root / "作業指示" / "材料番号をここから選択.png"):
        if c.exists():
            return c
    return None


def resolve_grade(grade: str, cfg: Optional[dict] = None, mats: Optional[list] = None) -> tuple[Optional[str], Optional[str]]:
    """見積の材質 → テックスの材質名。戻り値 (名前, 置き換えの説明)。決められなければ (None, None)。"""
    cfg = cfg or config()
    mats = mats or techs_materials(cfg)
    names = {_n(nm): nm for _, nm in mats}
    g = cfg["grade_map"].get(grade, grade) if grade else ""
    if not g:
        return None, None
    if _n(g) in names:
        return names[_n(g)], (f"{grade} → {names[_n(g)]}" if g != grade else None)
    for pre, to in cfg.get("grade_prefix") or []:
        if _n(g).startswith(_n(pre)) and _n(to) in names:
            return names[_n(to)], f"{grade} は一覧に無いので {names[_n(to)]} にしました(類似)"
    return None, None


def process_remark(rec: dict) -> str:
    """備考: 「mill+アルマイト+焼入れ」のように 加工+処理。"""
    from .estimate import PROCESS_LABEL  # noqa: F401  (表示名は使わず、コードを短く書く)
    pm = rec.get("process_main") or ""
    parts = [pm] if pm else []
    for sec in ("surface", "heat_treatment"):
        x = rec.get(sec) or {}
        code = x.get("code")
        if code and code not in ("NONE", "DEGREASE"):
            parts.append(_label(sec, code) or x.get("raw") or code)
    from .estimate import DEEP_HOLE_MARK               # φ4以下で20D超の穴(2026-10-29 ユーザー指示「見積・指示書に深さへの注意」)
    if any(str(r).startswith(DEEP_HOLE_MARK) for r in ((rec.get("estimate") or {}).get("reasons") or [])):
        parts.insert(0, DEEP_HOLE_MARK)                 # 備考は20字で切るので先頭に
    return "+".join(parts)


_LABELS: dict = {}


def _label(sec: str, code: str) -> Optional[str]:
    if not _LABELS:
        try:
            p = yaml.safe_load((CONFIG / "processes.yaml").read_text(encoding="utf-8")) or {}
            for k, key in (("surface", "surface_treatments"), ("heat_treatment", "heat_treatments")):
                _LABELS[k] = {x["code"]: x.get("label") for x in p.get(key) or []}
        except (OSError, ValueError):
            pass
    return (_LABELS.get(sec) or {}).get(code)


def _width(s: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in "WFA" else 1 for ch in s)


def _cut(s: str, zen: int) -> str:
    """全角 zen 字(半角 2*zen)までに切る。"""
    out, w = "", 0
    for ch in s or "":
        cw = 2 if unicodedata.east_asian_width(ch) in "WFA" else 1
        if w + cw > zen * 2:
            break
        out, w = out + ch, w + cw
    return out


def row_for(rec: dict, cfg: Optional[dict] = None) -> tuple[dict, list[str]]:
    """図面1ページ → 明細1行と注意。"""
    cfg = cfg or config()
    h, e, adj = rec.get("header") or {}, rec.get("estimate") or {}, rec.get("adjust") or {}
    warn: list[str] = []
    dn = h.get("drawing_no") or ""
    name = h.get("part_name") or ""
    from . import partial
    mark = partial.suffix(rec)                # 部分見積もりの印は、品名が長くても必ず残す(2026-12-25)
    if mark and _width(name + mark) > NAME_MAX * 2:
        name = _cut(name, max(1, NAME_MAX - (_width(mark) + 1) // 2))
    name += mark
    if _width(name) > NAME_MAX * 2:
        warn.append(f"{dn} 品名が全角{NAME_MAX}字を超えるので切りました: {name}")
        name = _cut(name, NAME_MAX)
    grade0 = (rec.get("material") or {}).get("grade") or ""
    grade, note = resolve_grade(grade0, cfg)
    if note:
        warn.append(f"{dn} 材質: {note}")
    dec = {} if mark else adj.get("decided") or {}
    qty = int(e.get("qty") or h.get("quantity") or 1)
    tol = (rec.get("dimensions") or {}).get("tolerance") or cfg.get("tolerance") or cfg.get("tolerance_default") or ""
    row: dict = {"品番": dn, "品名": name, "材質": grade or "", "公差": str(tol), "数量": qty, "単位": cfg.get("unit") or ""}
    # 金額(ユーザー 2026-10-23): 材料費 = 材料 / 加工の金額 = 外注費(か加工費。設定で選ぶ) / メッキ・焼入れ等 = 処理費
    mat = (e.get("material") or {}).get("yen_per_piece") or 0
    mach = (e.get("machining") or {}).get("yen_per_piece") or 0
    trt = (e.get("outsourcing") or {}).get("yen_per_piece") or 0
    sub = (e.get("subcontract") or {}).get("yen_per_piece") or float(adj.get("subcontract_yen") or 0)
    if dec.get("cost") is not None:               # 人が決めた原価(古いデータ)が優先。材料・外注・処理はそのまま、残りを加工に
        mach = max(float(dec["cost"]) - mat - trt - sub, 0)
        if float(dec["cost"]) < mat + trt + sub:
            warn.append(f"{dn} 決めた原価 {dec['cost']:,} が 材料+外注+処理 より小さいので、加工を0にしました")
    row["材料費単価"] = int(round(mat))
    row["加工費単価"] = int(round(mach))
    if sub:
        row["外注費単価"] = int(round(sub))
    if trt:
        row["処理費単価"] = int(round(trt))
    price = dec.get("unit_price") if dec.get("unit_price") is not None else e.get("unit_price")
    if price is not None:
        row["単価"] = int(round(price))
    rm = process_remark(rec) if cfg.get("auto_remark", True) else ""
    rm = "+".join(x for x in (rm, str(cfg.get("remark") or "")) if x)
    if rm:
        if _width(rm) > REMARK_MAX * 2:
            warn.append(f"{dn} 備考が全角{REMARK_MAX}字を超えるので切りました: {rm}")
        row["備考"] = _cut(rm, REMARK_MAX)
    if not dn:
        warn.append(f"{rec.get('id')} 図番がありません")
    if not grade0:
        warn.append(f"{dn} 材質がありません")
    if price is None:
        warn.append(f"{dn} 売価がありません(計算できていない)")
    return row, warn


def _safe(s: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", s).strip("_")[:40] or "見積"


def unresolved(recs: list[dict], cfg: Optional[dict] = None) -> list[dict]:
    """テックスの材質一覧に置き換えられない材質(事前に人に選んでもらう)。"""
    cfg = cfg or config()
    out: dict = {}
    for r in recs:
        g = (r.get("material") or {}).get("grade")
        if g and resolve_grade(g, cfg)[0] is None:
            out.setdefault(g, []).append((r.get("header") or {}).get("drawing_no") or r.get("id"))
    return [{"grade": g, "drawings": d} for g, d in out.items()]


def remember_grades(choices: dict) -> None:
    """人が選んだ材質の置き換えを覚える(次からは聞かない)。"""
    c = yaml.safe_load(CFG.read_text(encoding="utf-8")) if CFG.exists() else {}
    c = c or {}
    c["grade_map"] = {**(c.get("grade_map") or {}), **{k: v for k, v in choices.items() if v}}
    CFG.write_text("# 「自動入力の準備」(テックス入力用 JSON)の設定。見積アプリの「補正値」画面から保存\n"
                   + yaml.safe_dump(c, allow_unicode=True, sort_keys=False), encoding="utf-8")


def export(recs: list[dict], cfg: Optional[dict] = None, label: str = "", out_dir: Optional[Path] = None) -> dict:
    """JSON を保存先に書く。行数が多ければファイルを分ける(ファイル名の順番 = 入力される順番)。"""
    cfg = cfg or config()
    out_dir = Path(out_dir) if out_dir else Path(str(cfg.get("output_dir") or "").strip().strip('"'))
    if not str(out_dir) or str(out_dir) == ".":
        raise ValueError("保存先が決まっていません。「補正値」の画面で「自動入力の保存先」を決めてください")
    if not out_dir.exists():
        raise ValueError(f"保存先のフォルダがありません(見積アプリが動いているPCから見えるか確認): {out_dir}")
    rows, warns = [], []
    for r in recs:
        row, w = row_for(r, cfg)
        rows.append(row)
        warns += w
    n = max(1, int(cfg.get("max_rows_per_file") or 999))
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = f"{stamp}_{_safe(label)}" if label else f"{stamp}_自動見積"
    files = []
    chunks = [rows[i:i + n] for i in range(0, len(rows), n)] or [[]]
    for k, ch in enumerate(chunks, start=1):
        p = out_dir / (f"{base}_{k}.json" if len(chunks) > 1 else f"{base}.json")
        body = {"_作成": f"自動見積もり作成 {datetime.now():%Y-%m-%d %H:%M}"
                         + (f"({k}/{len(chunks)})" if len(chunks) > 1 else ""), "明細": ch}
        p.write_text(json.dumps(body, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        files.append(str(p))
    if len(chunks) > 1:
        warns.append(f"{len(rows)} 行あるので {len(chunks)} ファイルに分けました(テックスの見積入力は {n} 行まで)")
    return {"files": files, "rows": len(rows), "warnings": warns, "folder": str(out_dir)}


def open_folder(path: str) -> None:
    import os
    import subprocess
    import sys
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606  エクスプローラーで開く(見積アプリが動いているPCで開く)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


def pick_folder(initial: str = "", title: str = "自動入力の保存先(テックス入力の 入力フォルダ)を選ぶ") -> Optional[str]:
    """フォルダを選ぶ画面(エクスプローラーと同じ)を、見積アプリが動いているPCに出す。"""
    import tkinter as tk
    from tkinter import filedialog
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        d = filedialog.askdirectory(title=title, initialdir=initial or None, mustexist=True)
    finally:
        root.destroy()
    return d or None


# ---- 「自動入力」(ユーザー指示 2026-10-29) -----------------------------------------------
#  「自動入力の準備」(入力フォルダに置いて人が exe を起動)をやめ、ボタン1つで:
#   1) チェックした図面 → JSON を アプリのキャッシュ(.cache/techs)に作る(入力フォルダには置かない)
#   2) TechsInput.exe --file <JSON> --done <済フォルダ> --result <結果> を起動。見積入力画面が無ければ exe が人に促す(再確認/中止)
#   3) 選んだ全行が完全に入力できた時だけ、exe が JSON を済フォルダへ移す。アプリは各図面に techs_input を記録する
#  途中で終了・エラーなら何も記録しない(キャッシュの JSON は残る。もう一度押せばやり直せる)
#  2026-10-29 追加: どのPC(見積アプリが動いているPCも)でも、押したPCの exe を techsinput:// で起動し、
#   exe が見積アプリから入力データを受け取る(GET /api/techs/job)→ 入力 → 結果を返す(POST /api/techs/job_result)
import threading as _th

_JOBS: dict = {}          # ジョブ番号 → 状態(見積アプリが動いている間だけ。ファイルにも控えを置く)
_JOBS_LOCK = _th.Lock()
JOB_TTL_SEC = 3 * 3600    # 受け取られないまま、これより古いジョブは消す


def exe_path(cfg: Optional[dict] = None) -> Path:
    cfg = cfg or config()
    return Path(str(cfg.get("exe") or TECHS_ROOT / "DATA" / "bin" / "TechsInput" / "TechsInput.exe").strip().strip('"'))


def client_zip() -> Optional[Path]:
    """ほかの PC に渡す zip(DATA\\bin\\TechsInput と DATA\\config)。exe が変わった時だけ作り直す。exe が無ければ None(2026-12-20)"""
    import zipfile
    from .paths import CACHE
    exe = exe_path()
    data = exe.parents[2] if exe.exists() and exe.parents[2].name.upper() == "DATA" else None
    if not data:
        return None
    out = CACHE / "techs" / "techsinput_client.zip"
    stamp = max((p.stat().st_mtime for p in (data / "bin" / "TechsInput").rglob("*") if p.is_file()), default=0)
    if out.exists() and out.stat().st_mtime >= stamp:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        for sub in ("bin", "config"):
            for p in (data / sub).rglob("*"):
                if p.is_file():
                    zf.write(p, ("DATA/" + p.relative_to(data).as_posix()))
    tmp.replace(out)
    return out


def done_dir(cfg: Optional[dict] = None) -> Path:
    cfg = cfg or config()
    d = str(cfg.get("done_dir") or "").strip().strip('"')
    if d:
        return Path(d)
    return exe_path(cfg).parents[3] / "済フォルダ"      # テックス自動入力\DATA\bin\TechsInput\TechsInput.exe → テックス自動入力\済フォルダ


def is_local_client(ip: str) -> bool:
    """ボタンを押したのが、見積アプリが動いているこのPCか(exe はこのPCで動くので、他のPCからは押させない)"""
    import socket
    ip = (ip or "").replace("::ffff:", "")
    if ip in ("127.0.0.1", "::1", "localhost") or ip.startswith("127."):
        return True
    try:
        own = set(socket.gethostbyname_ex(socket.gethostname())[2])
        own |= {a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None)}
    except OSError:
        own = set()
    return ip in own


def _job_dir(job: str) -> Path:
    from .paths import CACHE
    return CACHE / "techs" / "jobs" / job


def _cleanup_jobs() -> None:
    import time
    now = time.time()
    with _JOBS_LOCK:
        for k in [k for k, v in _JOBS.items() if now - v.get("_t", now) > JOB_TTL_SEC and v.get("state") in ("waiting", "ok", "ng", "cancel")]:
            _JOBS.pop(k, None)


def create_job(recs: list[dict], ids: list[str], label: str = "", client: str = "", on_done=None) -> dict:
    """入力データ(JSON)を作ってジョブにする。まだ exe は起動しない。"""
    import secrets
    import time
    _cleanup_jobs()
    cfg = config()
    job = datetime.now().strftime("%Y%m%d%H%M%S") + "-" + secrets.token_hex(4)
    d = _job_dir(job)
    d.mkdir(parents=True, exist_ok=True)
    res = export(recs, cfg, label=label, out_dir=d)
    info = {"job": job, "ids": list(ids), "rows": res["rows"], "files": res["files"], "warnings": res["warnings"],
            "label": label, "client": client, "state": "waiting", "created_at": datetime.now().isoformat(timespec="seconds"),
            "_t": time.time(), "_on_done": on_done}
    with _JOBS_LOCK:
        _JOBS[job] = info
    return info


def job_public(job: str) -> Optional[dict]:
    with _JOBS_LOCK:
        j = _JOBS.get(job)
        return {k: v for k, v in j.items() if not k.startswith("_")} if j else None


def job_payload(job: str, pc: str = "", client_ip: str = "", reg_version=None) -> dict:
    """exe に渡す入力データ。受け取った時点でジョブは「入力中」"""
    with _JOBS_LOCK:
        j = _JOBS.get(job)
        if not j:
            return {"error": "このジョブはありません(見積アプリを起動し直したか、古いジョブです)。もう一度「自動入力」を押してください"}
        if j["state"] not in ("waiting",):
            return {"error": f"このジョブはもう使われています(状態: {j['state']})。もう一度「自動入力」を押してください"}
        j.update(state="running", pc=pc, fetched_at=datetime.now().isoformat(timespec="seconds"))
        files = list(j["files"])
    note_client(client_ip or "", pc, "ジョブを受け取った", reg_version)
    cfg = config()
    dd = str(cfg.get("done_dir") or "").strip().strip('"')
    return {"job": job, "rows": j["rows"], "done_dir": dd or None,
            "files": [{"name": Path(f).name, "body": json.loads(Path(f).read_text(encoding="utf-8"))} for f in files]}


def job_result(job: str, r: dict) -> dict:
    """exe からの結果。全行入った(ok)時だけ on_done で「テックス入力済み」にする"""
    with _JOBS_LOCK:
        j = _JOBS.get(job)
        if not j:
            return {"error": "このジョブはありません"}
        if j["state"] in ("ok", "ng", "cancel"):
            return {"state": j["state"], "duplicate": True}
    code = r.get("code")
    ok = bool(r.get("ok")) and code == 0
    if ok and j.get("_on_done"):
        try:
            j["_on_done"](list(j["ids"]), r)
        except Exception as ex:  # noqa: BLE001
            r = {**r, "error": f"入力済みの記録ができませんでした: {ex}"}
            ok = False
    state = "ok" if ok else ("cancel" if code == 3 else "ng")
    with _JOBS_LOCK:
        j.update({k: v for k, v in r.items() if k in ("code", "done", "total", "moved", "error", "pc")},
                 state=state, ended_at=datetime.now().isoformat(timespec="seconds"))
    if ok:
        import shutil
        shutil.rmtree(_job_dir(job), ignore_errors=True)     # 済フォルダへ移した。控えは要らない
    return {"state": state}


# ---- このPCで自動入力が使えるか(登録済みのPC)を覚える(2026-10-29) ------------------------------
#  exe が登録した時(--register --server)と、ジョブを受け取りに来た時に、そのPCのアドレスを記録する。
#  ブラウザが開いた時にこれを見て、「自動入力」ボタンにランプ(使える/未登録)を付け、押した時にすぐ判断する。
def _clients_file() -> Path:
    from .paths import CACHE
    return CACHE / "techs" / "clients.json"


def _norm_ip(ip: str) -> str:
    """このPC自身(127.0.0.1・::1・このPCのLANのアドレス)は全部同じ「このPC」として扱う。
    2026-10-29: 登録は 127.0.0.1 で記録されたのに、ブラウザは別のアドレス(::1 や LAN のアドレス)で来て「未登録」のままだった"""
    ip = (ip or "").replace("::ffff:", "")
    return "__this_pc__" if is_local_client(ip) else ip


REQUIRED_REG_VERSION = 1   # exe(remote.py)の REG_VERSION がこれより古い登録は「自動入力を更新」にする


def note_client(ip: str, pc: str = "", how: str = "", reg_version=None) -> None:
    f = _clients_file()
    try:
        d = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except (OSError, ValueError):
        d = {}
    old = d.get(_norm_ip(ip)) or {}
    d[_norm_ip(ip)] = {"pc": pc or old.get("pc") or "", "at": datetime.now().isoformat(timespec="seconds"), "how": how,
                       "reg_version": int(reg_version) if str(reg_version or "").isdigit() else old.get("reg_version", 0)}
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def client_info(ip: str) -> dict:
    """このアドレスのPCは登録済みか。→ {"local", "registered", "pc"}"""
    local = is_local_client(ip)
    try:
        d = json.loads(_clients_file().read_text(encoding="utf-8")) if _clients_file().exists() else {}
    except (OSError, ValueError):
        d = {}
    d = {_norm_ip(k): v for k, v in d.items()}     # 古い記録(127.0.0.1 など)も「このPC」にそろえて見る
    c = d.get(_norm_ip(ip)) or {}
    needs = bool(c) and int(c.get("reg_version") or 0) < REQUIRED_REG_VERSION
    # 2026-10-29: 見積アプリが動いているPCも、ほかのPCと同じ登録・同じ起動のしかた(techsinput://)にする
    return {"local": local, "registered": bool(c), "needs_update": needs, "pc": c.get("pc") or "", "at": c.get("at")}
