"""画像の図面の文字読み(OCR)をする別のプログラム(2026-12-24)。見積アプリの中で OCR をすると、部品が強制終了した時に
見積アプリごと落ちるため分けた。1行に1件の頼み(JSON)を受け、1行で返す。見積アプリが終わると入力が切れて自分も終わる"""
import json
import os
import sys
from pathlib import Path


def do(q: dict):
    op = q["op"]
    if op == "check":                                    # 部品が動くか(白い画像を1枚読む)。ここで落ちるのは図面ではなく PC の側の問題
        import numpy as np
        from quote import dimcheck, preread
        img = np.full((64, 256, 3), 255, np.uint8)
        for _, f in preread._engines():
            try:
                f(img)
            except Exception:  # noqa: BLE001  文字が無い画像で例外を出す版がある
                pass
        f = dimcheck._engine()
        if f:
            f(img)
        return bool(f or preread._engines())
    if op == "preread":
        from quote import preread
        return preread.read_page(Path(q["pdf"]))
    if op == "dim":
        from quote import dimcheck
        return dimcheck.read(Path(q["pdf"]))
    if op == "dim2":
        from quote import dimcheck
        return dimcheck.second(Path(q["pdf"]), q["first"])
    if op == "buy":
        from quote import buy_quotes as bq
        return bq.ocr_doc(q["rel"], q["sup"], q["date"], q["name"], q["sha"])
    if op == "look":                                     # 仕入先のフォーマット: 文字と縦の罫線
        from quote import buy_format
        return buy_format.look(q["rel"], int(q["page"]))
    raise ValueError(op)


if __name__ == "__main__":
    out = os.fdopen(os.dup(1), "w", encoding="ascii", newline="\n")      # 部品が画面に出す文字と、返事を混ぜない
    os.dup2(2, 1)
    import faulthandler
    if os.environ.get("AQ_FAULT"):                       # 強制終了した時に、どの部品の中だったかを残す
        faulthandler.enable(open(os.environ["AQ_FAULT"], "w", encoding="utf-8"))  # noqa: SIM115
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from quote import vc_fix
    vc_fix.preload()
    for line in sys.stdin:
        try:
            r = {"ok": True, "r": do(json.loads(line))}
        except Exception as ex:  # noqa: BLE001
            r = {"ok": False, "error": f"{type(ex).__name__}: {ex}"[:300]}
        out.write(json.dumps(r, default=str) + "\n")
        out.flush()
