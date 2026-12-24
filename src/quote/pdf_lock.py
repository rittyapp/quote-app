"""PDF の部品(PyMuPDF)を、アプリの中で同時に使わないための順番待ち(2026-12-24)。

PyMuPDF は複数のスレッドから同時に使えない(公式の説明: 誤動作や Python ごとの強制終了が起きる)。
図面を入れた直後は 取り込み・一覧の画像・寸法の照合・下読み が重なるので、PDF を開く・描く・閉じる所は必ずここを通す。
OCR や NAS への書き込みのような長い処理は、この中でしない(ほかの画像の表示が待たされる)。
"""
from __future__ import annotations

import functools
import threading
from contextlib import contextmanager

PDF = threading.RLock()


def serial(fn):
    """関数ごと順番待ちにする(短い処理だけ)"""
    @functools.wraps(fn)
    def g(*a, **k):
        with PDF:
            return fn(*a, **k)
    return g


@contextmanager
def opened(*a, **k):
    """開く・閉じるだけ順番待ち。中でページを読む・描く時は with PDF: を付ける"""
    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf
    with PDF:
        doc = pymupdf.open(*a, **k)
    try:
        yield doc
    finally:
        with PDF:
            doc.close()
