"""Canonical (internal) record format and hashing helpers.

Every merchant feed, whatever its shape, is mapped into `CanonicalRecord` before anything
else happens. Validation lives here, once, instead of being scattered across merchants.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator


def is_valid_gtin(code: str) -> bool:
    """GS1 check-digit validation for GTIN-8/12/13/14 (EAN/UPC)."""
    if not code.isdigit() or len(code) not in (8, 12, 13, 14):
        return False
    digits = [int(c) for c in code]
    check, body = digits[-1], digits[:-1][::-1]
    total = sum(d * (3 if i % 2 == 0 else 1) for i, d in enumerate(body))
    return (10 - total % 10) % 10 == check


class CanonicalRecord(BaseModel):
    store_external_id: str = Field(min_length=1, max_length=128)
    product_external_id: str = Field(min_length=1, max_length=128)
    name: str | None = Field(default=None, min_length=1, max_length=300)
    brand: str | None = Field(default=None, max_length=200)
    barcode: str | None = None
    size: str | None = Field(default=None, max_length=100)
    category: str | None = Field(default=None, max_length=200)
    image_url: str | None = None
    price_minor: int | None = Field(default=None, ge=0, le=10**10)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    available: bool | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)
    is_delete: bool = False

    @field_validator("barcode")
    @classmethod
    def _gtin(cls, v: str | None) -> str | None:
        if v is not None and not is_valid_gtin(v):
            raise ValueError("invalid GTIN (length or check digit)")
        return v

    @field_validator("image_url")
    @classmethod
    def _url(cls, v: str | None) -> str | None:
        if v is not None and not v.lower().startswith(("http://", "https://")):
            raise ValueError("image_url must be an http(s) URL")
        return v

    @model_validator(mode="after")
    def _required_unless_delete(self) -> "CanonicalRecord":
        if not self.is_delete:
            missing = [f for f in ("name", "price_minor", "available") if getattr(self, f) is None]
            if missing:
                raise ValueError(f"missing required fields: {', '.join(missing)}")
        return self


def stable_hash(data: dict) -> str:
    blob = json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def product_fields(r: CanonicalRecord) -> dict:
    return {
        "name": r.name,
        "brand": r.brand,
        "barcode": r.barcode,
        "size": r.size,
        "category": r.category,
        "image_url": r.image_url,
        "attributes": dict(r.attributes),
    }


def item_fields(r: CanonicalRecord) -> dict:
    return {"price_minor": r.price_minor, "currency": r.currency, "available": r.available}
