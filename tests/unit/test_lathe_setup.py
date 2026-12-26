"""旋盤モードで始まる初期設定(2026-12-26 ユーザー指示)"""
import shutil
import zipfile
from pathlib import Path

from quote import corr_book as cb
from quote import stock

ROOT = Path(__file__).resolve().parents[2]


def test_first_run_starts_in_lathe_mode_only_when_nothing_is_saved(tmp_path, monkeypatch):
    for k, v in (("FILE", "stock.json"), ("KEEP", "keep"), ("FIRST", "first_mode.txt")):
        monkeypatch.setattr(stock, k, tmp_path / v)
    monkeypatch.setitem(stock._C, "sig", None)
    for k, v in (("CORR", "corr.yaml"), ("PT", "pt.yaml"), ("BOOK", "book"), ("KEEP", "book/keep"), ("INDEX", "book/keep/履歴.json"), ("ERAS", "eras.json"), ("OWN_FIRST", "first.yaml")):
        monkeypatch.setattr(cb, k, tmp_path / v)
    monkeypatch.setattr(cb, "_mem", {})
    shutil.copy(cb.FIRST, tmp_path / "corr.yaml")
    assert not stock.first_run() and stock.load() == {}
    (tmp_path / "first_mode.txt").write_text("lathe")
    assert stock.first_run()
    v = stock.load()
    assert v["lathe"] and v["on"] and v["no_suppliers"] and v["migaki"] == {"on": True, "ld": 3, "steps": True} and len(v["items"]) > 100
    assert not (tmp_path / "first_mode.txt").exists()
    want = cb.clean(cb._yaml(cb.LATHE))
    assert want["corr"]["by_price"] and want["ptimes"]["base"] and not cb.changes(want, cb.current()) and not cb.changes(want, cb.first())      # 旋盤の補正値で始まり、「初期値に戻す」も同じ値
    cb.apply(cb.with_values(cb.current(), {"global": 1.2}), "保存", "人")
    stock.save({**v, "lathe": False})
    (tmp_path / "first_mode.txt").write_text("lathe")
    assert not stock.first_run() and not stock.load()["lathe"] and cb.current()["corr"]["global"] == 1.2          # 人が決めた設定は変えない


def test_setup_zips():
    for n in ("自動見積もりアプリサーバー初期設定", "自動見積もりアプリサーバー初期設定_旋盤モード"):
        z = zipfile.ZipFile(ROOT / f"{n}.zip")
        assert len(z.infolist()) == 4 and all(i.flag_bits & 0x800 and i.filename.startswith(n + "/") for i in z.infolist())
        b = z.read(f"{n}/setup.bat")
        t = b.decode("cp932")
        assert b.count(b"\n") == b.count(b"\r\n") and ("lathe_mode.txt" in t) == n.endswith("旋盤モード") and "GitHub" not in t
        assert z.read(f"{n}/はじめにお読みください.txt").startswith(b"\xef\xbb\xbf")
        assert z.read(f"{n}/利用許諾書.txt").decode("utf-8-sig").split() == (ROOT / "docs/利用許諾書.txt").read_text(encoding="utf-8-sig").split()
        u = z.read(f"{n}/アンインストール.bat")
        assert u == (ROOT / "セットアップ/アンインストール.bat").read_bytes() and u.count(b"\n") == u.count(b"\r\n") and u.decode("cp932").count("#PS#") == 1
        assert "アプリの消し方" in z.read(f"{n}/はじめにお読みください.txt").decode("utf-8-sig")
    assert "lathe_mode.txt" in (ROOT / "セットアップ/setup_install.ps1").read_text(encoding="utf-8-sig")


def test_no_duplicate_ids_in_pages():
    import re
    from collections import Counter
    for p in (ROOT / "app").glob("*.html"):
        t = re.sub(r"<script.*?</script>", "", p.read_text(encoding="utf-8"), flags=re.S)
        assert not [k for k, n in Counter(re.findall(r'\sid="([^"$]+)"', t)).items() if n > 1], p.name
