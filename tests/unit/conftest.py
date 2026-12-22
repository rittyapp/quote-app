"""テスト共通: 人の値の記録(db/human_facts.jsonl)を本物に書かないよう、テスト用の場所に向ける。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))


@pytest.fixture(autouse=True)
def _human_log(tmp_path, monkeypatch):
    from quote import store
    monkeypatch.setattr(store, "HUMAN_LOG", tmp_path / "human_facts.jsonl")
    monkeypatch.setattr(store, "_HUMAN", {"mtime": None, "data": {}})


# 見本データ(examples/)と材料の確認済みの価格(db/)には本物の図面・客先が入るので、GitHub には入れていない。
# それが無い環境では「失敗」ではなく「飛ばした(見本データが無い)」にする(2026-12-22)
_ROOT = Path(__file__).resolve().parents[2]
_HAS_EX = any((_ROOT / "examples").glob("*_p*.json"))
_HAS_MAT = (_ROOT / "db" / "material_prices.jsonl").exists()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item):
    out = yield
    if out.excinfo and not (_HAS_EX and _HAS_MAT):
        msg = str(out.excinfo[1])
        if (not _HAS_EX and ("examples" in msg or "見本が無い" in msg)) or (not _HAS_MAT and "確認済みの行が無い" in msg):
            out.force_exception(pytest.skip.Exception("見本データが無い環境なので飛ばしました"))
