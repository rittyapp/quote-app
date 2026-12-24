"""【5】の資料を読む別のプログラム(2026-12-23)。見積アプリが起動して、優先度を下げて使う。1行に1件の頼み(JSON)を受け、読めた明細を1行で返す。
DB には書かない(書くのは見積アプリ)。見積アプリが終わると、入力が切れるので自分も終わる"""
import json
import os
import sys
from pathlib import Path

if __name__ == "__main__":
    out = os.fdopen(os.dup(1), "w", encoding="ascii", newline="\n")      # 部品が画面に出す文字と、返事を混ぜない
    os.dup2(2, 1)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from quote import vc_fix
    vc_fix.preload()                                     # OCR の部品が古い Visual C++ の部品で落ちる PC のため
    from quote import buy_quotes as bq, read_profiles as rp
    for line in sys.stdin:
        try:
            q = json.loads(line)
            if q.get("profile"):                          # 読み方ファイルがある仕入先: 文字だけ読んで控えに置く(明細にするのは見積アプリ)
                import fitz
                p = bq.BUY / q["rel"]
                with fitz.open(p) as d:
                    n = d.page_count
                for i in range(1, n + 1):
                    rp.ocr_page(p, i)
                r = {"ok": True}
            else:
                r = {"ok": True, "rows": bq.ocr_doc(q["rel"], "", "", q.get("name") or "", q.get("sha") or "")}
        except Exception as ex:  # noqa: BLE001
            r = {"ok": False, "error": f"{type(ex).__name__}: {ex}"[:200]}
        out.write(json.dumps(r, default=str) + "\n")
        out.flush()
