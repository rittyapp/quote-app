"""解析AIの無駄づかいと、流用した単価の残りすぎを防ぐ(2026-12-24)"""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import agent_runner as ar  # noqa: E402
from quote.reuse import release_price  # noqa: E402


def test_ai_gets_the_app_python_first():
    e = ar.ai_env({"PATH": "/x"})
    assert e["PATH"].split(os.pathsep)[0] == str(Path(sys.executable).parent) and e["PATH"].endswith("/x")


def test_variant_blank_means_medium(monkeypatch):
    monkeypatch.setattr(ar, "_NO_VARIANT", set())
    assert ar.variant_of({"variant": None}) == "medium" and ar.variant_of({"variant": "high"}) == "high" and ar.variant_of({"variant": "default"}) == ""


def test_token_is_not_asked_again_on_restart(tmp_path, monkeypatch):
    asked = []
    f = tmp_path / "t.json"
    monkeypatch.setattr(ar, "_TOKEN_FILE", f)
    monkeypatch.setattr(ar, "check_token", lambda: asked.append(1) or {"ok": True})
    m = str(ar.config().get("model") or "")
    f.write_text(json.dumps({"ok": False, "at": "2026-12-24T12:00:00", "message": "x", "ts": time.time() - 60, "model": m}))
    assert ar.check_token_on_start()["ok"] is False and not asked
    f.write_text(json.dumps({"ok": True, "at": "2026-12-24T12:00:00", "message": "x", "ts": time.time() - 9e5, "model": m}))
    ar.check_token_on_start()
    assert asked


def _rec(**k):
    return {"id": "A_p001", "reuse": {"price": "前回の単価", "at": "2026-12-24T11:00:00"},
            "adjust": {"override_unit_price": 4200, "note": "前回と同じ図面(A_p001 2026-12-24)の単価 4,200 円を流用"},
            "extraction": {"status": "DONE", "by": "claude", "at": "2026-12-24T12:00:00"}, **k}


def test_reused_price_goes_after_reanalysis():
    r = _rec()
    assert release_price(r) and r["adjust"]["override_unit_price"] is None
    assert not release_price(_rec(extraction={"status": "DONE", "by": "流用", "at": "2026-12-24T11:00:00"}))      # 解析し直していない
    assert not release_price(_rec(adjust={"override_unit_price": 5000, "note": "前回と同じ図面(A_p001 2026-12-24)の単価 4,200 円を流用"}))   # 人が変えた値
    assert not release_price(_rec(adjust={"override_unit_price": 4200, "note": "客先と決めた"}))


def test_dup_mark_can_be_hidden_without_losing_the_drawing():
    from quote import store
    r = {"id": "A_p001", "reuse": {"dup": True, "from": "B_p001", "mark_off": False}}
    p = Path("x/A_p001.json")
    assert store.summary(r, p)["reuse"]["dup"]
    r["reuse"]["mark_off"] = True
    assert store.summary(r, p)["reuse"] is None
