"""コマンドライン入口。

    python run.py ingest            【1】見積もり前 の PDF → 【2】見積もり中/<PDF名>/ に移動・ページ分割・PNG・JSONひな形
    python run.py todo              事実が未入力(extraction.status=TODO)のページを一覧(= AI がこれから読む図面)
    python run.py price             【2】の JSON を全部計算し直す(config を変えた後など)
    python run.py check             JSON の必須項目・コード値の検査(AI が書いた JSON の確認)
    python run.py list              一覧を表示
    python run.py txt               社内TXT形式(先頭19列固定・タブ区切り)の一覧 → 【2】見積もり中/一覧.txt(viewer/index.html で開ける)
    python run.py review            見積もりの定期見直しの点検表(calibration/見積もり見直し.md)を作る
    python run.py app               見積アプリ(ブラウザ)を起動 = python app.py
    python run.py quote ID [ID..] --customer 客先名   見積書Excelを作る(アプリと同じもの)

  読み取りAI用(2026-11-19。見積もり依頼.md で使う):
    python run.py page ID                     そのページの今の値・再解析の指示・同じ案件の読み方・数量の手がかり
    python run.py zoom ID title br 100,200,600,500 [--rot 90]   図面の一部を PDF から高解像度で切り出す(_作業用 に保存)
    python run.py put ID 事実.json [--done]   書いてよい事実だけを JSON に入れる。--done で日時・モデル名・検査・片付け
    python run.py codes                       正規のコード値の早見表
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

if sys.platform == "win32" and __name__ == "__main__" and "TZ" in __import__("os").environ:
    # OpenCode から呼ばれると TZ(=UTC など)が付いてきて、時刻が9時間ずれる(2026-11-26)。TZ を外して自分を起動し直す
    import os as _os
    import subprocess as _sp
    _env = {k: v for k, v in _os.environ.items() if k != "TZ"}
    sys.exit(_sp.call([sys.executable, *sys.argv], env=_env))

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

from quote import store  # noqa: E402
from quote.estimate import Estimator  # noqa: E402


def cmd_ingest(_a):
    from quote.ingest import ingest_all
    made = ingest_all()
    print(f"{len(made)} ページを取り込みました。次: python run.py todo → AIが各JSONに事実を記入(docs/AI作業手順.md)")


def cmd_todo(_a):
    n = 0
    for p in store.iter_json():
        rec = store.load(p)
        if (rec.get("extraction") or {}).get("status") == "TODO":
            print(p.relative_to(ROOT))
            n += 1
    print(f"未入力 {n} ページ")


def cmd_price(_a):
    print(f"{store.recalc_all(Estimator())} ページを計算しました")


def cmd_check(_a):
    from quote.validate import validate
    bad = 0
    ids = getattr(_a, "ids", None) or []
    paths = [p for p in (store.find(i) for i in ids) if p] if ids else store.iter_json()
    for p in paths:
        errs = validate(store.load(p))
        if errs:
            bad += 1
            print(f"[NG] {p.name}")
            for e in errs:
                print("   -", e)
    print("OK" if not bad else f"{bad} ファイルに問題があります")


def cmd_list(_a):
    for p in store.iter_json():
        s = store.summary(store.load(p), p)
        print(f"{s['status'] or '-':12} {s['id'][:36]:36} {str(s['customer'] or '')[:18]:18} {str(s['part_name'] or '')[:18]:18} "
              f"q{s['qty'] or '-':>3} {s['unit_price'] or '':>8}")


def cmd_txt(_a):
    from quote.export_flat import merge_txt
    from quote.paths import WORK
    from quote.schema import DrawingRecord
    recs = [DrawingRecord.model_validate(store.load(p)) for p in store.iter_json()]
    out = WORK / "一覧.txt"
    out.write_text(merge_txt(recs), encoding="utf-8-sig", newline="")
    print(out)


def cmd_app(_a):
    import app
    app.main()


def cmd_quote(a):
    from quote.excel_quote import write_quote
    recs = [store.load(store.find(i)) for i in a.ids]
    print(write_quote(recs, {"customer": a.customer, "title": a.title or ""}))


def cmd_page(a):
    from quote import ai_tools
    print(ai_tools.page_info(a.id))


def cmd_zoom(a):
    from quote import ai_tools
    for line in ai_tools.zoom(a.id, a.where, a.rot):
        print(line)


def cmd_put(a):
    from quote import ai_tools
    print(ai_tools.put(a.id, a.file, a.done))


def cmd_review(_a):
    from quote import review
    print(f"作りました: {review.write()}")


def cmd_codes(_a):
    from quote import ai_tools
    print(ai_tools.codes())


def _log_call(a) -> None:
    """読み取りAIなどが run.py を実行した時刻だけを残す(結果は残さない。2026-11-25 ユーザー指示)。
    logs/ai_commands/<日付>.log に「時刻 TAB コマンド TAB ID など」。アプリがターミナルにも出す。失敗しても本来の処理は止めない"""
    try:
        from datetime import datetime
        now = datetime.now()
        what = [a.cmd]
        for k in ("id",):
            if getattr(a, k, None):
                what.append(str(getattr(a, k)))
        if getattr(a, "ids", None):
            what.append(" ".join(a.ids)[:120])
        if a.cmd == "zoom":
            what.append(" ".join(a.where)[:80])
        if a.cmd == "put" and getattr(a, "done", False):
            what.append("--done")
        d = ROOT / "logs" / "ai_commands"
        d.mkdir(parents=True, exist_ok=True)
        with open(d / f"{now:%Y-%m-%d}.log", "a", encoding="utf-8") as f:
            f.write(f"{now:%Y-%m-%d %H:%M:%S}\t" + "\t".join(what) + "\n")
    except Exception:  # noqa: BLE001
        pass


def cmd_qform_check(a):
    """解析AIが書いた mapping.yaml を検査する(エラーが無くなるまで直す)"""
    from quote import quote_sheet as qs
    from quote.paths import BASE
    import yaml
    d = Path(a.folder)
    if not d.is_absolute():
        d = BASE / d
    mp = yaml.safe_load((d / "mapping.yaml").read_text(encoding="utf-8")) or {}
    errs = qs.check_mapping(mp, (d / "見積書の型.xlsx").read_bytes())
    print("\n".join(errs) if errs else "OK: mapping.yaml は見積書の型.xlsx に合っています")
    raise SystemExit(1 if errs else 0)


def main():
    try:                                  # 読み取りAIのシェルでも日本語が化けないように(2026-11-19)
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("ingest", "todo", "price", "list", "txt", "app"):
        sub.add_parser(name)
    c = sub.add_parser("check")
    c.add_argument("ids", nargs="*", help="ページID(省略で【2】の全部)。読み取りAIは自分が書いたページだけ指定する")
    c = sub.add_parser("page")
    c.add_argument("id")
    c = sub.add_parser("zoom")
    c.add_argument("id")
    c.add_argument("where", nargs="+", help="title tl tr bl br top bottom left right / x0,y0,x1,y1(PNGの座標)。6つまで")
    c.add_argument("--rot", type=int, default=None, help="時計回りに回す角度(0/90/180/270。省略で source.rotation)")
    c = sub.add_parser("put")
    c.add_argument("id")
    c.add_argument("file", help="AIが書いた事実だけの JSON(_作業用/<ID>_facts.json など)")
    c.add_argument("--done", action="store_true", help="読み終えた: 状態 DONE・日時・モデル名を入れて検査する")
    sub.add_parser("codes")
    sub.add_parser("review")
    c = sub.add_parser("qform-check")
    c.add_argument("folder", help="見積書フォーマットのフォルダ(【4】提出用見積もり/見積書フォーマット/<名前>)")
    q = sub.add_parser("quote")
    q.add_argument("ids", nargs="+")
    q.add_argument("--customer", default="")
    q.add_argument("--title", default="")
    a = ap.parse_args()
    _log_call(a)
    {"ingest": cmd_ingest, "todo": cmd_todo, "price": cmd_price, "check": cmd_check, "list": cmd_list, "txt": cmd_txt,
     "app": cmd_app, "quote": cmd_quote, "page": cmd_page, "zoom": cmd_zoom, "put": cmd_put, "codes": cmd_codes, "review": cmd_review, "qform-check": cmd_qform_check}[a.cmd](a)


if __name__ == "__main__":
    main()
