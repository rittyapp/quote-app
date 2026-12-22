"""サーバー PC のディスクの画像の控え: 上限・古い物の自動削除・消されても困らない・正本が変わったら使わない(2026-12-22)"""
import os
import time

import pytest

from quote import local_cache as lc


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path)); monkeypatch.setenv("QUOTE_FORCE_NAS", "1")
    monkeypatch.setattr(lc, "_items", {}); monkeypatch.setattr(lc, "_total", 0); monkeypatch.setattr(lc, "_on", False)
    monkeypatch.setattr(lc, "_low", False); monkeypatch.setattr(lc, "FREE_MIN", 0); monkeypatch.setattr(lc, "LIMIT", 10_000)
    lc.start()
    return lc


def _restart(c):
    c._items.clear(); c._on = False; c.start()


def _size(c):
    return sum(f.stat().st_size for f in c.folder().iterdir())


def test_same_file_only(cache):
    cache.put("page", "A/a.png", (1, 5), b"x" * 100)
    assert cache.get("page", "A/a.png", (1, 5)) == b"x" * 100
    assert cache.get("page", "A/a.png", (2, 5)) is None and cache.get("thumbs", "A/a.png", (1, 5)) is None
    cache.put("page", "A/a.png", (2, 5), b"y" * 50)                     # 正本が変わった → 古い版は残さない
    assert len(list(cache.folder().iterdir())) == 1 and cache.stats()["files"] == 1 and cache._total == 50


def test_limit_and_age(cache):
    for i in range(50):
        cache.put("page", f"A/{i}.png", (i, 1), b"x" * 1000)
        assert _size(cache) <= 10_000 and cache._total == _size(cache)
    assert cache.get("page", "A/49.png", (49, 1)) and cache.get("page", "A/0.png", (0, 1)) is None      # 新しい物が残る
    old = time.time() - 91 * 86400
    names = sorted(f for f in cache.folder().iterdir())
    os.utime(names[0], (old, old))
    (cache.folder() / "zzz.tmp").write_bytes(b"x"); (cache.folder() / "人が置いた物.txt").write_bytes(b"x")
    other = cache.root() / "画像の控え_0123456789"; other.mkdir(); (other / "a").write_bytes(b"x"); os.utime(other / "a", (old, old))
    keep = cache.root() / "画像の控え_9876543210"; keep.mkdir(); (keep / "a").write_bytes(b"x")
    _restart(cache)
    assert not names[0].exists() and names[1].exists()                  # 90日使っていない物だけ消える
    assert not (cache.folder() / "zzz.tmp").exists() and (cache.folder() / "人が置いた物.txt").exists()
    assert not other.exists() and keep.exists()


def test_user_deletes(cache):
    import shutil
    cache.put("page", "A/a.png", (1, 5), b"x" * 100)
    shutil.rmtree(cache.folder())                                        # 使っている間に人がフォルダを消した
    assert cache.get("page", "A/a.png", (1, 5)) is None
    cache.put("page", "A/a.png", (1, 5), b"x" * 100)
    assert cache.get("page", "A/a.png", (1, 5)) == b"x" * 100
    f = next(cache.folder().iterdir()); f.write_bytes(b"x" * 7)          # 壊れた
    assert cache.get("page", "A/a.png", (1, 5)) is None and cache._total == 0


def test_low_disk(cache, monkeypatch):
    for i in range(8):
        cache.put("page", f"A/{i}.png", (i, 1), b"x" * 1000)
    monkeypatch.setattr(lc, "FREE_MIN", 10 ** 18); cache.tidy()
    assert cache._total <= 4000 and cache.stats()["low_disk"]
    cache.put("page", "A/new.png", (1, 1), b"x"); assert cache.get("page", "A/new.png", (1, 1)) is None


def test_not_on_nas(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path)); monkeypatch.delenv("QUOTE_FORCE_NAS", raising=False)
    monkeypatch.setattr(lc, "_on", False); lc.start()
    assert not lc.on() and not (tmp_path / "自動見積もり").exists()
