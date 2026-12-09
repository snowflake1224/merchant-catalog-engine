import csv

import pytest


@pytest.fixture()
def live(ingest):
    """Catalog in the state after v1, v2 and the incremental update."""
    ingest("freshmart", "freshmart_full_v1.csv")
    ingest("freshmart", "freshmart_full_v2.csv")
    ingest("freshmart", "freshmart_incremental.csv", "incremental")


def test_zero_price_feed_is_blocked_and_catalog_untouched(live, ingest, state):
    before = state("freshmart")
    run = ingest("freshmart", "freshmart_bad_zero_prices.csv")
    assert run.status == "BLOCKED"
    assert "zero_price_ratio" in run.regression_report["failed_checks"]
    assert state("freshmart") == before


def test_truncated_feed_is_blocked_and_nothing_is_deleted(live, ingest, state):
    before = state("freshmart")
    run = ingest("freshmart", "freshmart_bad_truncated.csv")
    assert run.status == "BLOCKED"
    failed = set(run.regression_report["failed_checks"])
    assert {"catalog_size_ratio", "delete_ratio", "dropped_store_ratio"} <= failed
    assert run.counters["items_deleted"] > 500  # what *would* have happened is still reported
    assert state("freshmart") == before


def test_schema_drift_fails_fast_with_reason(live, ingest, state):
    before = state("freshmart")
    run = ingest("freshmart", "freshmart_bad_schema_drift.csv")
    assert run.status == "FAILED" and "mrp" in run.error
    assert state("freshmart") == before


def test_empty_feed_is_a_hard_block_even_with_force(live, ingest, state):
    before = state("freshmart")
    run = ingest("freshmart", "freshmart_bad_empty.csv", force=True)
    assert run.status == "BLOCKED" and run.regression_report["hard_failed"]
    assert state("freshmart") == before


def test_force_overrides_soft_failures(live, ingest, counts):
    run = ingest("freshmart", "freshmart_bad_truncated.csv", force=True)
    assert run.status == "COMPLETED"
    assert counts("freshmart")[1] == 40


def test_first_load_has_no_baseline_so_comparison_checks_are_skipped(ingest):
    run = ingest("freshmart", "freshmart_full_v1.csv")
    names = {c["name"] for c in run.regression_report["checks"]}
    assert "delete_ratio" not in names and "catalog_size_ratio" not in names


def test_quarantine_ratio_guard(ingest, tmp_path):
    path = tmp_path / "mostly_bad.csv"
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["store_code", "sku", "product_name", "brand", "ean", "pack_size", "dept", "mrp", "stock_qty", "image", "discontinued"])
        w.writerow(["S1", "A", "Good Item", "B", "", "", "Snacks", "10", "5", "", ""])
        for i in range(5):
            w.writerow(["S1", f"X{i}", "Bad", "B", "", "", "Snacks", "oops", "5", "", ""])
    run = ingest("freshmart", path)
    assert run.status == "BLOCKED" and "quarantine_ratio" in run.regression_report["failed_checks"]
