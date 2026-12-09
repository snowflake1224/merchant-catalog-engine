"""Scripted walkthrough: `python -m app.cli demo --reset`."""
from __future__ import annotations

from pathlib import Path

from sqlalchemy import func, select

from app.ingestion.pipeline import run_ingestion
from app.ingestion.rollback import rollback_run
from app.models import ACTIVE, Item, Product, QuarantineRecord

SAMPLE = Path("sample_data")


def run_demo(Session, mappings, settings) -> int:
    if not (SAMPLE / "freshmart_full_v1.csv").exists():
        print("sample_data/ missing - run: python scripts/generate_sample_feeds.py"); return 2

    def counts(db, merchant):
        p = db.scalar(select(func.count()).select_from(Product).where(Product.merchant_id == merchant, Product.status == ACTIVE))
        from app.models import Store
        i = db.scalar(select(func.count()).select_from(Item).join(Store, Item.store_id == Store.id)
                      .where(Store.merchant_id == merchant, Item.status == ACTIVE))
        return p, i

    def step(title: str, merchant: str, filename: str, sync="full", **kw):
        print(f"\n\033[1m{title}\033[0m\n  feed: {filename}  sync={sync} {kw or ''}")
        with Session() as db:
            run = run_ingestion(db, mappings[merchant], SAMPLE / filename, sync, feed_store_dir=settings.feed_store_dir, **kw)
            c = run.counters or {}
            print(f"  -> {run.status}  ({run.duration_ms} ms)")
            if run.error:
                print(f"     error: {run.error}")
            show = {k: v for k, v in c.items() if k not in ("warnings", "reason", "matches_run") and v}
            if show:
                print("     " + ", ".join(f"{k}={v}" for k, v in show.items()))
            failed = [ck for ck in (run.regression_report or {}).get("checks", []) if not ck["passed"]]
            for ck in failed:
                print(f"     GUARD FAILED: {ck['name']} = {ck['value']} (needs {ck['comparator']} {ck['threshold']})")
            p, i = counts(db, merchant)
            print(f"     catalog now: {p} active products, {i} active items")
            return run.id

    print("\033[1m== Merchant Catalog Integration Engine : demo ==\033[0m")
    r1 = step("1. Onboard FreshMart (CSV, dirty data)", "freshmart", "freshmart_full_v1.csv")
    with Session() as db:
        print("  quarantined rows:")
        for q in db.scalars(select(QuarantineRecord).where(QuarantineRecord.run_id == r1).order_by(QuarantineRecord.row_number)):
            print(f"     row {q.row_number}: " + "; ".join(f"{e['field']}: {e['message']}" for e in q.errors))
    step("2. Same feed again -> idempotent, nothing re-applied", "freshmart", "freshmart_full_v1.csv")
    step("3. Next full sync: price/stock changes, new + removed products", "freshmart", "freshmart_full_v2.csv")
    step("4. Incremental: 6 price changes + 4 discontinued items", "freshmart", "freshmart_incremental.csv", "incremental")
    step("5. DISASTER A: every price is 0 -> must be blocked", "freshmart", "freshmart_bad_zero_prices.csv")
    step("6. DISASTER B: truncated feed (one store, 40 rows) -> must be blocked", "freshmart", "freshmart_bad_truncated.csv")
    step("7. DISASTER C: merchant renamed a column -> schema drift", "freshmart", "freshmart_bad_schema_drift.csv")
    step("8. DISASTER D: header-only feed -> hard block, cannot be forced", "freshmart", "freshmart_bad_empty.csv", force=True)
    step("9. Reconciliation (dry run) of an ID-churn feed", "freshmart", "freshmart_idchurn_full.csv", dry_run=True)
    with Session() as db:
        before = {p.barcode: p.id for p in db.scalars(select(Product).where(Product.merchant_id == "freshmart", Product.status == ACTIVE))}
    r_churn = step("10. Apply it: merchant renamed every SKU; match on barcode keeps our UUIDs", "freshmart", "freshmart_idchurn_full.csv")
    with Session() as db:
        after = {p.barcode: p.id for p in db.scalars(select(Product).where(Product.merchant_id == "freshmart", Product.status == ACTIVE))}
        same = sum(1 for b, u in before.items() if after.get(b) == u)
        print(f"     internal UUIDs preserved for {same}/{len(before)} products")
    with Session() as db:
        print("\n\033[1m11. Roll back the ID-churn run\033[0m")
        rb = rollback_run(db, r_churn)
        print(f"  -> {rb.status}")
    step("12. Onboard Medico (nested JSON, paise, enum stock)", "medico", "medico_full_v1.json")
    step("13. Onboard Mercato (semicolon CSV, latin-1, EU decimals, ja/nein)", "mercato", "mercato_full_v1.csv")
    print("\nDone. Try:  python -m app.cli runs   |   uvicorn app.main:create_app --factory\n")
    return 0
