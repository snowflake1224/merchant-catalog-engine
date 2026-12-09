"""Declarative per-merchant mapping configuration (YAML) and its loader."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, model_validator

from app.mapping.transforms import TRANSFORMS

ALLOWED_FIELDS = {"name", "brand", "barcode", "size", "category", "image_url", "price", "available"}
REQUIRED_FIELDS = {"name", "price", "available"}


class FieldSpec(BaseModel):
    column: str | None = None          # CSV header, or dotted path into JSON
    default: Any = None
    transforms: list[str] = Field(default_factory=list)
    value_map: dict[str, Any] = Field(default_factory=dict)  # case-insensitive, applied first
    optional: bool = False             # optional columns do not trigger schema-drift failure


class CsvOptions(BaseModel):
    delimiter: str = ","
    encoding: str = "utf-8-sig"


class GuardConfig(BaseModel):
    """Regression-detection thresholds. Tune per merchant; defaults are conservative."""

    min_valid_rows: int = 1                       # hard: an empty feed can never be applied
    max_quarantine_ratio: float = 0.10
    min_catalog_ratio: float = 0.60               # full sync: feed items / previously active items
    max_delete_ratio: float = 0.20
    max_dropped_store_ratio: float = 0.25
    max_zero_price_ratio: float = 0.02
    max_unavailable_ratio: float = 0.80
    max_missing_category_ratio: float = 0.50
    max_extreme_price_change_ratio: float = 0.05
    extreme_price_factor: float = 5.0


class MappingConfig(BaseModel):
    merchant_id: str
    name: str
    format: Literal["csv", "json"]
    currency: str = "INR"
    price_unit: Literal["major", "minor"] = "major"
    csv: CsvOptions = Field(default_factory=CsvOptions)
    json_records_path: str | None = None
    store_id: FieldSpec | None = None
    default_store_id: str | None = None
    product_id: FieldSpec
    fields: dict[str, FieldSpec]
    attributes: dict[str, FieldSpec] = Field(default_factory=dict)
    delete_flag: FieldSpec | None = None
    guard: GuardConfig = Field(default_factory=GuardConfig)

    def all_specs(self) -> list[FieldSpec]:
        specs = [self.product_id, *self.fields.values(), *self.attributes.values()]
        if self.store_id:
            specs.append(self.store_id)
        if self.delete_flag:
            specs.append(self.delete_flag)
        return specs

    def required_columns(self) -> list[str]:
        return sorted({s.column for s in self.all_specs() if s.column and not s.optional})

    @model_validator(mode="after")
    def _validate(self) -> "MappingConfig":
        unknown = set(self.fields) - ALLOWED_FIELDS
        if unknown:
            raise ValueError(f"unknown canonical fields: {sorted(unknown)}")
        missing = REQUIRED_FIELDS - set(self.fields)
        if missing:
            raise ValueError(f"mapping must define: {sorted(missing)}")
        if not self.store_id and not self.default_store_id:
            raise ValueError("define store_id or default_store_id")
        for spec in self.all_specs():
            for t in spec.transforms:
                if t not in TRANSFORMS:
                    raise ValueError(f"unknown transform {t!r}; available: {sorted(TRANSFORMS)}")
        return self


def load_mapping(path: Path) -> MappingConfig:
    with open(path, encoding="utf-8") as fh:
        return MappingConfig.model_validate(yaml.safe_load(fh))


def load_mappings(directory: str | Path) -> dict[str, MappingConfig]:
    out: dict[str, MappingConfig] = {}
    for p in sorted(Path(directory).glob("*.y*ml")):
        cfg = load_mapping(p)
        out[cfg.merchant_id] = cfg
    return out
