"""図面詳細の「1か所の分」をこの図面だけ変える・ロック(2026-12-21)"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from quote import pricing_edit as pe  # noqa: E402
from quote.estimate import Estimator  # noqa: E402

GOLD = Path(__file__).resolve().parents[1] / "golden" / "AB010.json"


def test_drawing_unit_overrides_global():
    est = Estimator()
    r = json.loads(GOLD.read_text(encoding="utf-8"))
    items = [it for it in est.estimate(r)["machining"]["items"] if it.get("vkey") and it.get("count") and it.get("vol_cm3") is None]
    it = items[0]
    r["adjust"] = {"unit_minutes": {it["vkey"]: it["unit_min"] * 3 + 1}}
    it2 = next(x for x in est.estimate(r)["machining"]["items"] if x.get("vkey") == it["vkey"])
    assert it2["drawing_unit"] and abs(it2["unit_min"] - (it["unit_min"] * 3 + 1)) < 1e-6
    est.ptimes = {**(est.ptimes or {}), "variants": {it["vkey"]: 0.1}}          # 全体の値を変えても、この図面の値が勝つ
    it3 = next(x for x in est.estimate(r)["machining"]["items"] if x.get("vkey") == it["vkey"])
    assert abs(it3["unit_min"] - (it["unit_min"] * 3 + 1)) < 1e-6
    v = pe.view(est, r, pe.clean_adjust({"drawing_factor": 1}))                  # 画面のプレビューでも消えない
    assert any(x.get("drawing_unit") for x in v["estimate"]["machining"]["items"])
