from decimal import Decimal

import pytest

from app.domain import is_valid_gtin
from app.mapping import transforms as t


@pytest.mark.parametrize("raw,expected", [
    ("₹ 1,299.50", Decimal("1299.50")), ("Rs. 40", Decimal("40")), ("40.00", Decimal("40.00")),
    (12.5, Decimal("12.5")), (7, Decimal("7")), ("-45.00", Decimal("-45.00")), ("  99  ", Decimal("99")),
])
def test_parse_price(raw, expected):
    assert t.parse_price(raw) == expected


@pytest.mark.parametrize("raw,expected", [("1.299,50", Decimal("1299.50")), ("4,99", Decimal("4.99")), ("65,47", Decimal("65.47"))])
def test_parse_price_eu(raw, expected):
    assert t.parse_price_eu(raw) == expected


def test_parse_price_rejects_garbage():
    with pytest.raises(ValueError):
        t.parse_price("N/A")


@pytest.mark.parametrize("raw,expected", [("Y", True), ("yes", True), ("IN_STOCK", True), ("ja", True),
                                          ("0", False), ("OUT_OF_STOCK", False), ("nein", False), (True, True)])
def test_to_bool(raw, expected):
    assert t.to_bool(raw) is expected


def test_to_bool_rejects_unknown():
    with pytest.raises(ValueError):
        t.to_bool("MAYBE")


def test_qty_to_bool():
    assert t.qty_to_bool("12") and t.qty_to_bool("1.0") and not t.qty_to_bool("0")


@pytest.mark.parametrize("raw,expected", [("500ML", "500 ml"), ("500 Ml", "500 ml"), ("1 L", "1 l"),
                                          ("250gm", "250 g"), ("6 pcs", "6 pcs"), ("family  pack", "family pack")])
def test_normalize_size(raw, expected):
    assert t.normalize_size(raw) == expected


def test_smart_title_only_touches_uniform_case():
    assert t.smart_title("AURORA COLA") == "Aurora Cola"
    assert t.smart_title("aurora cola") == "Aurora Cola"
    assert t.smart_title("iPhone Case") == "iPhone Case"


def test_collapse_ws_and_digits():
    assert t.collapse_ws("  a   b ") == "a b"
    assert t.digits_only("890 1234-5678") == "89012345678"


def test_gtin_checksum():
    assert is_valid_gtin("4006381333931")      # real EAN-13
    assert not is_valid_gtin("4006381333932")  # wrong check digit
    assert not is_valid_gtin("12345")          # wrong length
    assert not is_valid_gtin("40063813339ab")
