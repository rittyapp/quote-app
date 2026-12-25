"""全体表示で囲んだ所だけを、原本から大きく描く(2026-12-25)"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
fitz = pytest.importorskip("fitz")
import app  # noqa: E402


def test_clip_is_drawn_large_and_in_place():
    d = fitz.open(); p = d.new_page(width=1000, height=500)
    p.draw_rect(fitz.Rect(800, 400, 1000, 500), fill=(0, 0, 0))
    for rot in (0, 180):
        p.set_rotation(rot)
        r = (.8, .8, 1, 1) if not rot else (0, 0, .2, .2)                # 回転したページでも、見えている向きの割合で切り出す
        x = fitz.Pixmap(app._page_clip(d.tobytes(), r))
        assert abs(x.width - 2600) <= 2 and x.pixel(x.width // 2, x.height // 2)[:3] == (0, 0, 0)
        y = fitz.Pixmap(app._page_clip(d.tobytes(), (.3, .3, .5, .5)))
        assert y.pixel(y.width // 2, y.height // 2)[:3] == (255, 255, 255)
