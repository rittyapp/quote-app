"""資料のページが図面かを見る別のプログラム(2026-12-24)。1行に1件 [名前, 場所] を受け、{"k","n","d"} を1行で返す。DB には書かない"""
import hashlib
import json
import os
import sys
from pathlib import Path

if __name__ == "__main__":
    out = os.fdopen(os.dup(1), "w", encoding="ascii", newline="\n")      # 部品が画面に出す文字と、返事を混ぜない
    os.dup2(2, 1)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from quote import vc_fix
    vc_fix.preload()
    import cv2  # noqa: F401
    import fitz
    from quote.buy_draw import is_drawing
    out.write("ready\n")
    out.flush()
    for ln in sys.stdin:
        k, p = json.loads(ln)
        try:
            data = Path(p).read_bytes()
            with fitz.open(stream=data, filetype="pdf") as d:
                r = {"k": k, "s": hashlib.sha256(data).hexdigest(), "n": d.page_count, "d": [i + 1 for i in range(d.page_count) if is_drawing(d[i])]}
        except Exception as ex:  # noqa: BLE001
            r = {"k": k, "n": 0, "d": [], "s": "", "error": f"{type(ex).__name__}: {ex}"[:200]}
        out.write(json.dumps(r) + "\n")
        out.flush()
