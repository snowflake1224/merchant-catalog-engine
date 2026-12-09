"""Raw merchant row -> CanonicalRecord, collecting per-field errors instead of raising."""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from pydantic import ValidationError

from app.domain import CanonicalRecord
from app.mapping.config import FieldSpec, MappingConfig
from app.mapping.transforms import TRANSFORMS


@dataclass
class MappedRow:
    row_number: int
    raw: dict
    record: CanonicalRecord | None = None
    errors: list[dict] = field(default_factory=list)


def get_path(raw: dict, path: str) -> Any:
    if path in raw:
        return raw[path]
    cur: Any = raw
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def extract(spec: FieldSpec, raw: dict, field_name: str, errors: list[dict]) -> Any:
    val = get_path(raw, spec.column) if spec.column else None
    if isinstance(val, str):
        val = val.strip() or None
    if val is None:
        val = spec.default
    if val is None:
        return None
    if spec.value_map:
        lowered = {str(k).strip().lower(): v for k, v in spec.value_map.items()}
        val = lowered.get(str(val).strip().lower(), val)
    original = val
    for name in spec.transforms:
        try:
            val = TRANSFORMS[name](val)
        except Exception as exc:  # noqa: BLE001 - any transform failure is a data error
            errors.append({"field": field_name, "code": "transform_failed",
                           "message": f"{name}: {exc}", "value": repr(original)[:80]})
            return None
        if val is None:
            break
    return val


def _to_minor(price: Any, unit: str) -> int:
    d = Decimal(str(price))
    if unit == "major":
        d = d * 100
    return int(d.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def map_row(row_number: int, raw: dict, cfg: MappingConfig) -> MappedRow:
    out = MappedRow(row_number=row_number, raw=raw)
    errs = out.errors

    store = extract(cfg.store_id, raw, "store_id", errs) if cfg.store_id else cfg.default_store_id
    product = extract(cfg.product_id, raw, "product_id", errs)
    values = {name: extract(spec, raw, name, errs) for name, spec in cfg.fields.items()}
    attrs = {k: extract(spec, raw, f"attributes.{k}", errs) for k, spec in cfg.attributes.items()}
    is_delete = extract(cfg.delete_flag, raw, "delete_flag", errs) if cfg.delete_flag else False
    if errs:
        return out

    price_minor = None
    if values.get("price") is not None:
        try:
            price_minor = _to_minor(values["price"], cfg.price_unit)
        except Exception as exc:  # noqa: BLE001
            errs.append({"field": "price", "code": "transform_failed", "message": str(exc)})
            return out

    payload = {
        "store_external_id": None if store is None else str(store),
        "product_external_id": None if product is None else str(product),
        "name": values.get("name"),
        "brand": values.get("brand"),
        "barcode": values.get("barcode"),
        "size": values.get("size"),
        "category": values.get("category"),
        "image_url": values.get("image_url"),
        "price_minor": price_minor,
        "currency": cfg.currency,
        "available": values.get("available"),
        "attributes": {k: v for k, v in attrs.items() if v is not None},
        "is_delete": bool(is_delete),
    }
    try:
        out.record = CanonicalRecord.model_validate(payload)
    except ValidationError as exc:
        for e in exc.errors():
            errs.append({
                "field": ".".join(str(x) for x in e["loc"]) or "record",
                "code": e["type"],
                "message": e["msg"],
            })
    return out
