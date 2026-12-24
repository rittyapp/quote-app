import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from quote import to_pdf  # noqa: E402


def _pages(b):
    fitz = pytest.importorskip("fitz")
    with fitz.open(stream=b, filetype="pdf") as d:
        return [(round(p.rect.width), round(p.rect.height)) for p in d]


def _im(mode="RGB"):
    im = Image.new("RGB", (900, 600), "white")
    ImageDraw.Draw(im).rectangle((100, 100, 400, 300), outline="black", width=5)
    return im.convert(mode)


@pytest.mark.parametrize("ext,fmt,mode,kw", [
    (".png", "PNG", "RGBA", {}), (".jpg", "JPEG", "RGB", {}), (".jfif", "JPEG", "CMYK", {}), (".tif", "TIFF", "1", {"compression": "group4"}), (".tif", "TIFF", "RGB", {"compression": "jpeg"}),
    (".bmp", "BMP", "RGB", {}), (".dib", "DIB", "RGB", {}), (".gif", "GIF", "P", {}), (".webp", "WEBP", "RGBA", {}), (".jp2", "JPEG2000", "RGB", {}), (".ico", "ICO", "RGBA", {})])
def test_kinds(tmp_path, ext, fmt, mode, kw):
    p = tmp_path / ("図面 1" + ext)
    _im(mode).save(p, fmt, **kw)
    assert len(_pages(to_pdf.safe(p))) == 1


def test_heic_avif(tmp_path):
    ph = pytest.importorskip("pillow_heif")
    ph.register_heif_opener()
    _im().save(tmp_path / "a.heic", "HEIF")
    assert _pages(to_pdf.safe(tmp_path / "a.heic"))
    from PIL import features
    if features.check("avif"):
        _im().save(tmp_path / "a.avif", "AVIF")
        assert _pages(to_pdf.safe(tmp_path / "a.avif"))


def test_multi_page_fax(tmp_path):
    _im("1").save(tmp_path / "f.tif", save_all=True, append_images=[_im("1"), _im("1")], compression="group4", dpi=(200, 200))
    assert len(_pages(to_pdf.safe(tmp_path / "f.tif"))) == 3


def test_phone_photo_is_turned(tmp_path):
    ex = Image.Exif()
    ex[0x0112] = 6                                    # 右に90度回して見る写真
    _im().save(tmp_path / "p.jpg", exif=ex)
    w, h = _pages(to_pdf.safe(tmp_path / "p.jpg"))[0]
    assert h > w and h <= 1192                        # 縦向き・A3 に収まる


def test_svg_and_broken(tmp_path):
    (tmp_path / "a.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" width="200" height="100"><rect x="5" y="5" width="50" height="50"/></svg>')
    assert _pages(to_pdf.safe(tmp_path / "a.svg"))
    (tmp_path / "b.tif").write_bytes(b"II*\0" + b"\xff" * 400)
    with pytest.raises(ValueError, match="開けませんでした"):
        to_pdf.safe(tmp_path / "b.tif")
