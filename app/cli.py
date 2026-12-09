"""Operator CLI.  python -m app.cli --help"""
from __future__ import annotations

import argparse
import json
import sys

from sqlalchemy import select

from app.config import get_settings
from app.db import drop_db, init_db, make_engine, make_session_factory
from app.ingestion.pipeline import ConcurrentRunError, run_ingestion
from app.ingestion.rollback import RollbackError, rollback_run
from app.mapping.config import load_mappings
from app.models import IngestionRun, QuarantineRecord


def _setup():
    s = get_settings()
    engine = make_engine(s.database_url)
    init_db(engine)
    return s, engine, make_session_factory(engine), load_mappings(s.mappings_dir)


def summarize(run: IngestionRun) -> str:
    c = run.counters or {}
    keys = ["rows_total", "rows_valid", "rows_quarantined", "duplicates_dropped",
            "products_created", "products_updated", "products_remapped", "products_deleted",
            "items_created", "items_updated", "items_unchanged", "items_deleted"]
    body = " ".join(f"{k.replace('rows_', 'r_').replace('products_', 'p_').replace('items_', 'i_')}={c[k]}" for k in keys if k in c)
    failed = (run.regression_report or {}).get("failed_checks")
    extra = f" guard_failed={failed}" if failed else ""
    err = f" error={run.error}" if run.error else ""
    return f"{run.status:<10} {run.merchant_id}/{run.sync_type} [{run.duration_ms}ms] {body}{extra}{err}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="catalog", description="Merchant Catalog Integration Engine")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="create tables")
    sub.add_parser("merchants", help="list configured merchants")
    p = sub.add_parser("ingest", help="ingest a feed file")
    p.add_argument("merchant"); p.add_argument("file")
    p.add_argument("--sync", choices=["full", "incremental"], default="full")
    p.add_argument("--dry-run", action="store_true"); p.add_argument("--force", action="store_true")
    p = sub.add_parser("runs", help="recent runs"); p.add_argument("--merchant"); p.add_argument("--limit", type=int, default=15)
    p = sub.add_parser("quarantine", help="rejected rows of a run"); p.add_argument("run_id"); p.add_argument("--limit", type=int, default=20)
    p = sub.add_parser("report", help="full JSON report of a run"); p.add_argument("run_id")
    p = sub.add_parser("rollback", help="undo the latest completed run"); p.add_argument("run_id")
    p = sub.add_parser("demo", help="scripted end-to-end scenario on sample_data/")
    p.add_argument("--reset", action="store_true", help="DROP and recreate all tables first")
    args = ap.parse_args(argv)

    settings, engine, Session, mappings = _setup()

    if args.cmd == "init":
        print("tables ready"); return 0
    if args.cmd == "merchants":
        for c in mappings.values():
            print(f"{c.merchant_id:<12} {c.format:<5} {c.currency}  {c.name}")
        return 0
    if args.cmd == "demo":
        from app.demo import run_demo
        if args.reset:
            drop_db(engine); init_db(engine)
        return run_demo(Session, mappings, settings)

    with Session() as db:
        if args.cmd == "ingest":
            if args.merchant not in mappings:
                print(f"unknown merchant {args.merchant!r}; have {sorted(mappings)}", file=sys.stderr); return 2
            try:
                run = run_ingestion(db, mappings[args.merchant], args.file, args.sync, dry_run=args.dry_run,
                                    force=args.force, feed_store_dir=settings.feed_store_dir)
            except ConcurrentRunError as exc:
                print(exc, file=sys.stderr); return 3
            print(run.id); print(summarize(run))
            return 0 if run.status in ("COMPLETED", "DRY_RUN", "SKIPPED") else 1
        if args.cmd == "runs":
            q = select(IngestionRun).order_by(IngestionRun.started_at.desc()).limit(args.limit)
            if args.merchant:
                q = q.where(IngestionRun.merchant_id == args.merchant)
            for r in db.scalars(q):
                print(r.id[:8], summarize(r))
            return 0
        if args.cmd == "quarantine":
            for q in db.scalars(select(QuarantineRecord).where(QuarantineRecord.run_id == args.run_id)
                                .order_by(QuarantineRecord.row_number).limit(args.limit)):
                print(f"row {q.row_number}: " + "; ".join(f"{e['field']}: {e['message']}" for e in q.errors))
            return 0
        if args.cmd == "report":
            r = db.get(IngestionRun, args.run_id)
            if r is None:
                print("run not found", file=sys.stderr); return 2
            print(json.dumps({"status": r.status, "counters": r.counters, "regression_report": r.regression_report,
                              "error": r.error}, indent=2, default=str))
            return 0
        if args.cmd == "rollback":
            try:
                print(summarize(rollback_run(db, args.run_id)))
            except RollbackError as exc:
                print(exc, file=sys.stderr); return 1
            return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
