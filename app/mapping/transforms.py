"""Named, composable field transforms referenced from merchant mapping files.

Mapping files stay declarative (`transforms: [collapse_ws, smart_title]`); the code that
runs lives here, is unit-tested, and is shared by every merchant.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

_TRUE = {"1", "true", "t", "yes", "y", "in_stock", "instock", "in stock", "available", "ja"}
_FALSE = {"0", "false", "f", "no", "n", "out_of_stock", "outofstock", "out of stock", "unavailable", "nein"}
_NUM = re.compile(r"-?(?:\d[\d.,]*|\.\d+)")
_UNIT_FIX = re.compile(r"(?<=\d)(Ml|Kg|Gm|G|L|Pcs)\b")


def strip(v: Any) -> Any:
    return v.strip() if isinstance(v, str) else v


def lower(v: Any) -> Any:
    return v.lower() if isinstance(v, str) else v


def upper(v: Any) -> Any:
    return v.upper() if isinstance(v, str) else v


def collapse_ws(v: Any) -> Any:
    return re.sub(r"\s+", " ", v).strip() if isinstance(v, str) else v


def smart_title(v: Any) -> Any:
    """Title-case only when the source is all-upper or all-lower; keep deliberate casing."""
    if not isinstance(v, str):
        return v
    if v.isupper() or v.islower():
        v = v.title()
        v = _UNIT_FIX.sub(lambda m: m.group(1).lower(), v)
    return v


def digits_only(v: Any) -> str | None:
    out = re.sub(r"\D", "", str(v))
    return out or None


def _to_decimal(token: str) -> Decimal:
    try:
        return Decimal(token)
    except InvalidOperation as exc:
        raise ValueError(f"not a number: {token!r}") from exc


def parse_price(v: Any) -> Decimal:
    """US-style amounts: '₹ 1,299.50', 'Rs. 40', 40, 12.5 -> Decimal."""
    if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool):
        return Decimal(str(v))
    m = _NUM.search(str(v))
    if not m:
        raise ValueError(f"no numeric price in {v!r}")
    return _to_decimal(m.group(0).replace(",", ""))


def parse_price_eu(v: Any) -> Decimal:
    """European-style amounts: '1.299,50' -> Decimal('1299.50')."""
    if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool):
        return Decimal(str(v))
    m = _NUM.search(str(v))
    if not m:
        raise ValueError(f"no numeric price in {v!r}")
    return _to_decimal(m.group(0).replace(".", "").replace(",", "."))


def to_bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    if s in _TRUE:
        return True
    if s in _FALSE:
        return False
    raise ValueError(f"cannot interpret {v!r} as boolean")


def qty_to_bool(v: Any) -> bool:
    """Stock quantity -> availability (> 0 means available)."""
    try:
        return int(float(str(v).strip())) > 0
    except ValueError as exc:
        raise ValueError(f"not a quantity: {v!r}") from exc


def normalize_size(v: Any) -> Any:
    """'500ML' / '500 Ml' / '500 ml' -> '500 ml'; leaves unrecognised strings alone."""
    if not isinstance(v, str):
        return v
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([A-Za-z]+)\s*", v)
    if not m:
        return collapse_ws(v)
    unit = {"gm": "g", "gms": "g", "ltr": "l", "pc": "pcs", "piece": "pcs", "pieces": "pcs"}.get(
        m.group(2).lower(), m.group(2).lower()
    )
    return f"{m.group(1)} {unit}"


TRANSFORMS: dict[str, Callable[[Any], Any]] = {
    f.__name__: f
    for f in (
        strip, lower, upper, collapse_ws, smart_title, digits_only, parse_price, parse_price_eu,
        to_bool, qty_to_bool, normalize_size,
    )
}
