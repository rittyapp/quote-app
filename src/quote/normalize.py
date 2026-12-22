"""サイズ整列・重量計算・表記ゆれ正規化(材質/仕入れ材料/表面処理/工程)。設定は config/*.yaml。"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import yaml

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


def sort_sizes(sizes) -> list[float]:
    """サイズは必ず小さい順(サイズ1<=サイズ2<=サイズ3)。"""
    return sorted(float(s) for s in sizes)


def weight_g(sizes_mm, density_g_cm3: float) -> float:
    """3辺(mm)×比重 → 重量(g)。AB010: 11×100×250mm×7.85 = 2158.75g。"""
    a, b, c = sort_sizes(sizes_mm)
    return a * b * c / 1000.0 * density_g_cm3


_DROP = re.compile(r"[\s\-_‐‑–—ー・･()\[\]（）「」『』,、。.]")


def _n(s: str) -> str:
    """比較用に正規化: 全角→半角, 小文字, 空白・記号除去。"""
    return _DROP.sub("", unicodedata.normalize("NFKC", str(s))).lower()


@dataclass
class Match:
    code: Optional[str]
    label: Optional[str]
    how: Optional[str]  # exact / partial / None


class _AliasIndex:
    def __init__(self, entries: list[tuple[str, str, list[str]]]):
        # entries: (code, label, aliases)
        self.exact: dict[str, tuple[str, str]] = {}
        self.partial: list[tuple[int, str, str, str]] = []
        for code, label, aliases in entries:
            for a in {code, label, *aliases}:
                key = _n(a)
                if not key:
                    continue
                self.exact.setdefault(key, (code, label))
                self.partial.append((len(key), key, code, label))
        self.partial.sort(reverse=True)  # 長い別名を優先

    def find(self, text: Optional[str]) -> Match:
        if not text or not str(text).strip():
            return Match(None, None, None)
        key = _n(text)
        if key in self.exact:
            c, l = self.exact[key]
            return Match(c, l, "exact")
        for ln, k, c, l in self.partial:
            if ln >= 2 and k in key:
                return Match(c, l, "partial")
        return Match(None, None, None)


class Catalog:
    """config の読み込みと正規化・単価参照。"""

    def __init__(self, config_dir: Path | str = CONFIG_DIR):
        d = Path(config_dir)
        from . import fresh
        load = lambda n: fresh.yaml_load(d / n)  # noqa: E731
        self.supply = load("supply_forms.yaml")
        self.materials = load("materials.yaml")
        self.processes = load("processes.yaml")
        pricing_path = d / "material_pricing.yaml"
        self.pricing = load("material_pricing.yaml") if pricing_path.exists() else {}

        self.supply_by_code = {f["code"]: f for f in self.supply["forms"]}
        self._supply_idx = _AliasIndex([(f["code"], f["label"], f.get("aliases", [])) for f in self.supply["forms"]])
        self._grade_idx = _AliasIndex([(g, g, a) for g, a in self.materials.get("aliases", {}).items()])
        self._proc_idx = _AliasIndex(
            [(p["code"], p["label"], p.get("aliases", [])) for p in self.processes["processes"]]
        )
        self._surf_idx = _AliasIndex(
            [(s["code"], s["label"], s.get("aliases", [])) for s in self.processes["surface_treatments"]]
        )

    def supply_form(self, text) -> Match:
        return self._supply_idx.find(text)

    def grade(self, text) -> Match:
        return self._grade_idx.find(text)

    def process(self, text) -> Match:
        return self._proc_idx.find(text)

    def surface(self, text) -> Match:
        return self._surf_idx.find(text)

    def density(self, grade: str) -> Optional[float]:
        return (self.materials["materials"].get(grade) or {}).get("density")

    def base_price(self, grade: str) -> Optional[float]:
        return (self.materials["materials"].get(grade) or {}).get("base_price_yen_per_kg")

    def k1(self, supply_code: str) -> Optional[float]:
        f = self.supply_by_code.get(supply_code)
        return None if not f else (f.get("k1") or {}).get("value")
