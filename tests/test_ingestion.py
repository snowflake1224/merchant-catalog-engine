from sqlalchemy import select

from app.models import QuarantineRecord


def test_first_load_creates_catalog_and_quarantines_bad_rows(ingest, counts, manifest, Session):
    run = ingest("freshmart", "freshmart_full_v1.csv")
    m = manifest["freshmart_v1"]
    assert run.status == "COMPLETED"
    assert run.counters["rows_total"] == m["rows_total"]
    assert run.counters["rows_valid"] == m["clean_unique_rows"]
    assert run.counters["rows_quarantined"] == m["bad_rows"]
    assert run.counters["duplicates_dropped"] == m["exact_duplicates"]
    assert counts("freshmart")[1] == m["clean_unique_rows"]
    with Session() as db:
        q = db.scalars(select(QuarantineRecord).where(QuarantineRecord.run_id == run.id)).all()
        codes = {e["code"] for r in q for e in r.errors}
    assert {"malformed_row", "duplicate_key_conflict", "transform_failed"} <= codes
    assert len(q) == m["bad_rows"]


def test_same_feed_twice_is_skipped_and_changes_nothing(ingest, state):
    ingest("freshmart", "freshmart_full_v1.csv")
    before = state("freshmart")
    again = ingest("freshmart", "freshmart_full_v1.csv")
    assert again.status == "SKIPPED"
    assert state("freshmart") == before


def test_format_noise_does_not_create_false_changes(ingest, manifest):
    """v2 re-renders every row with different casing/whitespace/price formats; unchanged
    rows must still hash identically after normalisation."""
    ingest("freshmart", "freshmart_full_v1.csv")
    run = ingest("freshmart", "freshmart_full_v2.csv")
    assert run.status == "COMPLETED"
    c = run.counters
    assert c["products_created"] == manifest["freshmart_v2"]["new_products"]
    assert c["products_deleted"] == manifest["freshmart_v2"]["removed_products"]
    assert c["products_updated"] == manifest["freshmart_v2"]["renamed_products"]
    assert c["items_unchanged"] > 0.7 * manifest["freshmart_v2"]["rows"]


def test_incremental_updates_and_flagged_deletes_only(ingest, counts, manifest):
    ingest("freshmart", "freshmart_full_v1.csv")
    ingest("freshmart", "freshmart_full_v2.csv")
    before = counts("freshmart")[1]
    run = ingest("freshmart", "freshmart_incremental.csv", "incremental")
    inc = manifest["freshmart_incremental"]
    assert run.status == "COMPLETED"
    assert run.counters["items_updated"] == inc["price_changes"]
    assert run.counters["items_deleted"] == inc["discontinued"]
    assert counts("freshmart")[1] == before - inc["discontinued"] == manifest["freshmart_live_items_after_incremental"]


def test_incremental_never_deletes_by_omission(ingest, counts):
    ingest("freshmart", "freshmart_full_v2.csv")
    before = counts("freshmart")
    ingest("freshmart", "freshmart_incremental.csv", "incremental")  # tiny feed, must not wipe the rest
    assert counts("freshmart")[1] >= before[1] - 4


def test_all_three_merchants_land_in_one_canonical_model(ingest, counts, manifest):
    assert ingest("medico", "medico_full_v1.json").status == "COMPLETED"
    assert ingest("mercato", "mercato_full_v1.csv").status == "COMPLETED"
    assert counts("medico")[1] == manifest["medico_v1"]["clean_rows"]
    assert counts("mercato")[1] == manifest["mercato_v1"]["rows_total"]


def test_barcode_id_churn_keeps_internal_uuid(ingest, Session, counts):
    from app.models import ACTIVE, Product
    ingest("freshmart", "freshmart_full_v1.csv")
    ingest("freshmart", "freshmart_full_v2.csv")
    ingest("freshmart", "freshmart_incremental.csv", "incremental")
    with Session() as db:
        before = {p.barcode: p.id for p in db.scalars(select(Product).where(Product.status == ACTIVE))}
    run = ingest("freshmart", "freshmart_idchurn_full.csv")
    assert run.status == "COMPLETED"
    assert run.counters["products_remapped"] == len(before)
    assert "products_created" not in run.counters and "items_created" not in run.counters
    with Session() as db:
        rows = db.scalars(select(Product).where(Product.status == ACTIVE)).all()
        assert {p.barcode: p.id for p in rows} == before
        assert all(p.external_id.startswith("FM-") for p in rows)


def test_dry_run_changes_nothing_but_reports_the_plan(ingest, state, counts):
    ingest("freshmart", "freshmart_full_v1.csv")
    before = state("freshmart")
    run = ingest("freshmart", "freshmart_full_v2.csv", dry_run=True)
    assert run.status == "DRY_RUN" and run.counters["items_updated"] > 0
    assert state("freshmart") == before


def test_every_run_is_recorded_with_checksum_and_duration(ingest, Session):
    run = ingest("mercato", "mercato_full_v1.csv")
    assert len(run.feed_checksum) == 64 and run.duration_ms is not None and run.finished_at is not None
