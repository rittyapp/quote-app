"""図面1枚 = JSON1ファイル の正本スキーマ (pydantic v2)。

- TXT/CSV はこのJSONから export_flat.py で自動生成する派生物。正本は常にJSON。
- すべてのモデルは extra="allow": 将来項目を足しても、古いコード/ファイルが壊れず、未知項目も往復で保持される。
- 加工特徴(穴数・タップ数・段取り数 など)は features に持ち、価格計算(machining_time.py)の入力になる。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

SCHEMA_VERSION = "0.2"


class _M(BaseModel):
    model_config = ConfigDict(extra="allow")


class Source(_M):
    pdf: Optional[str] = None
    page: Optional[int] = None
    split_pdf: Optional[str] = None
    sha256: Optional[str] = None
    page_tags: list[str] = Field(default_factory=list)


class Header(_M):
    customer: Optional[str] = None
    drawing_no: Optional[str] = None
    part_name: Optional[str] = None
    quantity: Optional[int] = None


class Material(_M):
    grade_raw: Optional[str] = None      # 図面表記のまま(例: SS400)
    grade: Optional[str] = None          # 正規化(materials.yaml)
    supply_raw: Optional[str] = None     # 仕入れ材料(TXTの「材料」列。例: 6F)
    supply_code: Optional[str] = None    # 正規化(supply_forms.yaml。例: HOT_6F)
    system: Optional[str] = None         # 熱間圧延/冷間引抜/押出/注型 など
    shape: Optional[str] = None          # ブロック/丸棒/板 など(TXTの「材料形状」)


class Surface(_M):
    raw: Optional[str] = None            # 表題欄で丸印が付いた項目(例: 黒染)
    code: Optional[str] = None


class Dimensions(_M):
    unit: Literal["mm", "inch"] = "mm"
    finished_sizes: list[float] = Field(default_factory=list)  # 必ず小さい順 [最小, 中間, 最大]
    diameter_mm: Optional[float] = None  # 旋盤部品: 最大外径
    length_mm: Optional[float] = None    # 旋盤部品: 全長
    source: Optional[Literal["dimension_line", "title_block", "scale_estimate", "manual"]] = None

    @field_validator("finished_sizes")
    @classmethod
    def _sorted3(cls, v: list[float]) -> list[float]:
        if len(v) not in (0, 3):
            raise ValueError("finished_sizes は0個または3個(小さい順に自動整列)")
        return sorted(v)


class Weights(_M):
    finished_g: Optional[float] = None   # 図面寸法の体積×比重(TXTの「重さ(g)」)
    stock_g: Optional[float] = None      # 購入する素材の重量(材料価格計算に使う)


class HoleGroup(_M):
    kind: Literal["through", "blind", "tap", "reamer", "counterbore", "pin", "other"]
    count: int = Field(default=1, ge=1)
    dia_mm: Optional[float] = None
    thread: Optional[str] = None         # 例: M3, M6x1.0
    depth_mm: Optional[float] = None
    tolerance: Optional[str] = None      # 例: M6(-0.001/-0.009)
    note: Optional[str] = None


class GeoTol(_M):
    type: str                            # 平行度/平面度/直角度/同軸度/位置度/円筒度 ...
    value_mm: Optional[float] = None
    datum: Optional[str] = None


class Roughness(_M):
    ra: Optional[float] = None
    finish: Optional[str] = None         # G=研削仕上げ 等
    where: Optional[str] = None


class Features(_M):
    holes: list[HoleGroup] = Field(default_factory=list)
    pocket_count: int = 0
    slot_count: int = 0
    groove_count: int = 0
    thread_cut_count: int = 0            # 旋盤のねじ切り
    chamfer_count: int = 0
    taper_count: int = 0
    faces_to_machine: Optional[int] = None
    tight_tolerance_dims: int = 0        # ±0.02以下など、厳しい寸法公差の数
    geometric_tolerances: list[GeoTol] = Field(default_factory=list)
    roughness: list[Roughness] = Field(default_factory=list)
    heat_treatment: Optional[str] = None
    setups_estimated: Optional[int] = None  # 段取り数(向き替え回数)の推定。ルールで算出

    def _count(self, *kinds: str) -> int:
        return sum(h.count for h in self.holes if h.kind in kinds)

    @property
    def hole_count(self) -> int:
        return sum(h.count for h in self.holes)

    @property
    def tap_count(self) -> int:
        return self._count("tap")

    @property
    def reamer_count(self) -> int:
        return self._count("reamer")


class ProcessStep(_M):
    seq: int
    label: str                           # processes.yaml の label
    code: Optional[str] = None
    family: Optional[str] = None
    metrics: dict[str, Any] = Field(default_factory=dict)  # 例 {"hole_count": 10}
    time_min: Optional[float] = None
    internal: Optional[bool] = None
    cost_yen: Optional[float] = None


class MaterialPricing(_M):
    # 材料価格 = 材料重量kg × 基準単価 × k1(仕入区分) × k2(小口/サイズ) × k3(市況) + 固定費
    stock_weight_g: Optional[float] = None
    base_price_yen_per_kg: Optional[float] = None
    k1: Optional[float] = None
    k2: Optional[float] = None
    k3: Optional[float] = None
    fixed_fees_yen: Optional[float] = None
    price_yen: Optional[float] = None    # システムの計算値
    actual_yen: Optional[float] = None   # 人が確定した値(校正の正解データ)
    status: Literal["OK", "NEEDS_INPUT", "NA"] = "NA"
    reasons: list[str] = Field(default_factory=list)


class Pricing(_M):
    material_yen: Optional[float] = None
    machining_yen: Optional[float] = None
    plating_yen: Optional[float] = None
    outsourcing_yen: Optional[float] = None
    total_yen: Optional[float] = None
    tiers: dict[str, dict[str, float]] = Field(default_factory=dict)  # 数量段階ごとの価格


class Quality(_M):
    status: Literal["OK", "NEEDS_REVIEW", "SKIP", "ERROR"] = "NEEDS_REVIEW"
    review_reasons: list[str] = Field(default_factory=list)
    confidence_overall: Optional[float] = None
    confidence: dict[str, float] = Field(default_factory=dict)


class Provenance(_M):
    pipeline_version: Optional[str] = None
    ocr_engine: Optional[str] = None
    llm_model: Optional[str] = None
    prompt_version: Optional[str] = None
    processed_at: Optional[str] = None


class DrawingRecord(_M):
    schema_version: str = SCHEMA_VERSION
    source: Source = Field(default_factory=Source)
    header: Header = Field(default_factory=Header)
    material: Material = Field(default_factory=Material)
    surface: Surface = Field(default_factory=Surface)
    dimensions: Dimensions = Field(default_factory=Dimensions)
    weights: Weights = Field(default_factory=Weights)
    features: Features = Field(default_factory=Features)
    process_main: Optional[str] = None   # lathe / mill / lathe+mill / resin / fabrication / other
    process_steps: list[ProcessStep] = Field(default_factory=list)
    material_pricing: MaterialPricing = Field(default_factory=MaterialPricing)
    pricing: Pricing = Field(default_factory=Pricing)
    quality: Quality = Field(default_factory=Quality)
    provenance: Provenance = Field(default_factory=Provenance)


def load_record(path: str | Path) -> DrawingRecord:
    return DrawingRecord.model_validate(json.loads(Path(path).read_text(encoding="utf-8-sig")))


def save_record(rec: DrawingRecord, path: str | Path) -> None:
    Path(path).write_text(
        json.dumps(rec.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
