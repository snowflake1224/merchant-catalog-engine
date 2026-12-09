import pytest
from pydantic import ValidationError

from app.mapping.config import MappingConfig
from app.mapping.mapper import map_row


def test_freshmart_row_is_normalised(cfgs):
    raw = {"store_code": "BLR-001", "sku": "SKU-1", "product_name": "  AURORA   COLA  ", "brand": "AURORA",
           "ean": "8900000010004", "pack_size": "500ML", "dept": "BEV", "mrp": "₹ 1,299.50", "stock_qty": "12",
           "image": "https://x.example/a.jpg", "discontinued": ""}
    m = map_row(1, raw, cfgs["freshmart"])
    assert not m.errors
    r = m.record
    assert (r.name, r.brand, r.size, r.category) == ("Aurora Cola", "Aurora", "500 ml", "Beverages")
    assert r.price_minor == 129950 and r.available is True and r.is_delete is False and r.currency == "INR"


def test_medico_nested_json_in_paise(cfgs):
    raw = {"store": {"id": "MED-1"}, "sku": "M-1", "title": "Paracetamol 500 mg", "manufacturer": "Cura",
           "gtin": "8900000070008", "pack": "10 tablets", "category": {"name": "Pain Relief"},
           "pricing": {"amount_paise": 2550, "currency": "INR"}, "stock": "IN_STOCK", "rx_required": True}
    m = map_row(1, raw, cfgs["medico"])
    assert not m.errors, m.errors
    assert m.record.price_minor == 2550 and m.record.store_external_id == "MED-1"
    assert m.record.attributes == {"prescription_required": True}


def test_mercato_european_decimal_and_default_store(cfgs):
    raw = {"Artikelnr": "A-1", "Bezeichnung": "Käse", "Marke": "Bergland", "Barcode": "4000000001003",
           "Preis": "1.299,50", "Verfuegbar": "ja", "Kategorie": "Molkerei"}
    m = map_row(1, raw, cfgs["mercato"])
    assert not m.errors, m.errors
    assert m.record.price_minor == 129950 and m.record.currency == "EUR"
    assert m.record.store_external_id == "MERCATO-ONLINE" and m.record.available is True


def test_errors_are_collected_per_field_not_raised(cfgs):
    raw = {"store_code": "S", "sku": "1", "product_name": "X", "brand": "", "ean": "123", "pack_size": "",
           "dept": "", "mrp": "free", "stock_qty": "many"}
    m = map_row(1, raw, cfgs["freshmart"])
    assert m.record is None
    fields = {e["field"] for e in m.errors}
    assert {"price", "available"} <= fields


def test_delete_row_needs_only_ids(cfgs):
    raw = {"store_code": "S", "sku": "1", "discontinued": "Y"}
    m = map_row(1, raw, cfgs["freshmart"])
    assert not m.errors and m.record.is_delete


def test_config_rejects_unknown_transform():
    with pytest.raises(ValidationError):
        MappingConfig.model_validate({
            "merchant_id": "x", "name": "X", "format": "csv", "default_store_id": "s",
            "product_id": {"column": "id"},
            "fields": {"name": {"column": "n", "transforms": ["does_not_exist"]},
                       "price": {"column": "p"}, "available": {"column": "a"}}})


def test_config_requires_core_fields():
    with pytest.raises(ValidationError):
        MappingConfig.model_validate({"merchant_id": "x", "name": "X", "format": "csv", "default_store_id": "s",
                                      "product_id": {"column": "id"}, "fields": {"name": {"column": "n"}}})
