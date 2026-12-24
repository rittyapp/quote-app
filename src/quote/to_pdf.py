"""Windows で普通に開ける画像を PDF に変える(2026-12-24 ユーザー指示)。

使う時は safe(元のファイル) → PDF の中身。別のプログラムで変えるので、変わった画像で部品が強制終了しても見積アプリは落ちない。
複数ページの TIF(FAX など)は、ページごとに分かれる。スマホの写真は、撮った向きに直す。
"""
from __future__ import annotations

import io
import subprocess
import sys
import tempfile
from pathlib import Path

IMAGE_EXT = (".png", ".jpg", ".jpeg", ".jpe", ".jfif", ".tif", ".tiff", ".bmp", ".dib", ".gif", ".webp", ".heic", ".heif", ".avif", ".jp2",
             ".ico", ".wmf", ".emf", ".xps", ".oxps", ".svg")
_FIRST = (".png", ".tif", ".tiff", ".bmp", ".gif", ".jp2", ".xps", ".oxps", ".svg")        # PyMuPDF が元の画質のまま変えられる物
_KIND = {".oxps": "xps", ".tif": "tiff"}


def convert(src: Path) -> bytes:
    ext, data = src.suffix.lower(), src.read_bytes()
    if ext in _FIRST:
        try:
            try:
                import pymupdf
            except ImportError:
                import fitz as pymupdf
            with pymupdf.open(stream=data, filetype=_KIND.get(ext, ext[1:])) as doc:
                if doc.page_count:
                    return doc.convert_to_pdf()
        except Exception:  # noqa: BLE001  だめなら Pillow で
            pass
    from PIL import Image, ImageOps, ImageSequence
    Image.MAX_IMAGE_PIXELS = None                            # A0 のスキャンは大きい
    if ext in (".heic", ".heif", ".avif"):
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
        except ImportError:
            if ext != ".avif":
                raise ValueError("HEIC(iPhone の写真)を開く部品がまだ入っていません。見積アプリを更新するか、JPG にして入れてください") from None
    pages = []
    with Image.open(io.BytesIO(data)) as im:
        for fr in ImageSequence.Iterator(im) if ext in (".tif", ".tiff") else [im]:
            dpi = fr.info.get("dpi") or (0, 0)
            p = ImageOps.exif_transpose(fr)
            if p.mode in ("RGBA", "LA", "P", "PA"):          # 透明な所は白
                p = p.convert("RGBA")
                bg = Image.new("RGB", p.size, "white")
                bg.paste(p, mask=p.getchannel("A"))
                p = bg
            elif p.mode not in ("1", "L", "RGB"):
                p = p.convert("RGB")
            p = p.copy()
            x = float(dpi[0] or 0)
            p.info["dpi"] = (x, x) if 100 <= x <= 1300 else (max(p.size) / (420 / 25.4),) * 2       # 大きさの情報が無い写真は A3 に収める
            pages.append(p)
    out = io.BytesIO()
    d = pages[0].info["dpi"][0]
    pages[0].save(out, "PDF", resolution=d, save_all=True, append_images=pages[1:], quality=92)
    return out.getvalue()


def safe(src: Path, timeout: int = 180) -> bytes:
    """別のプログラムで変える。できない時は ValueError(人に見せる理由)"""
    kw = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
    with tempfile.TemporaryDirectory() as td:
        dst = Path(td) / "o.pdf"
        try:
            r = subprocess.run([sys.executable, "-X", "utf8", str(Path(__file__).resolve()), str(src), str(dst)], capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL, **kw)
        except subprocess.TimeoutExpired:
            raise ValueError("変えるのに時間がかかりすぎました(画像が大きすぎます)") from None
        if r.returncode == 0 and dst.exists():
            return dst.read_bytes()
        msg = r.stderr.decode("utf-8", "replace").strip().splitlines()
        raise ValueError(msg[-1][:200] if r.returncode == 3 and msg else f"この画像は開けませんでした(壊れているか、特殊な形式です。番号 {r.returncode})")


def safe_bytes(data: bytes, ext: str) -> bytes:
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / ("i" + ext.lower())
        p.write_bytes(data)
        return safe(p)


if __name__ == "__main__":
    here = str(Path(__file__).resolve().parent)              # このフォルダの部品名(calendar など)が標準の部品より先に選ばれないように
    sys.path[:] = [x for x in sys.path if x and str(Path(x).resolve()) != here]
    try:
        Path(sys.argv[2]).write_bytes(convert(Path(sys.argv[1])))
    except Exception as ex:  # noqa: BLE001
        print(ex if isinstance(ex, ValueError) else "この画像は開けませんでした(壊れているか、特殊な形式です)", file=sys.stderr)
        sys.exit(3)
