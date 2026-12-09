"""Orchestrates one ingestion run end to end.

    checksum -> lock -> idempotency check -> parse/validate -> plan -> guard -> (apply) -> record

Every outcome (COMPLETED, BLOCKED, FAILED, SKIPPED, DRY_RUN) is persisted as an IngestionRun,
so on-call can always answer "what happened to the last feed from merchant X?".
"""
from __future__ import annotations

import logging
import shutil
import time
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, object_session

from app import metrics
from app.ingestion.applier import apply_plan
from app.ingestion.guard import evaluate_guard, profile_feed
from app.ingestion.parser import parse_feed
from app.ingestion.planner import build_plan
from app.ingestion.readers import FeedError, file_checksum
from app.mapping.config import MappingConfig
from app.models import IngestionRun, Merchant, QuarantineRecord, new_uuid, utcnow

log = logging.getLogger("catalog.ingest")


class ConcurrentRunError(Exception):
    pass


def _fail(session: Session, run_id: str, message: str) -> IngestionRun:
    session.rollback()
    run = session.get(IngestionRun, run_id)
    run.status, run.error, run.finished_at = "FAILED", message, utcnow()
    session.commit()
    return run


def run_ingestion(
    session: Session,
    cfg: MappingConfig,
    feed_path: str | Path,
    sync_type: str = "full",
    *,
    dry_run: bool = False,
    force: bool = False,
    feed_store_dir: str = "data/feeds",
    parent_run_id: str | None = None,
    stale_minutes: int = 30,
    max_quarantine_rows: int = 10_000,
) -> IngestionRun:
    if sync_type not in ("full", "incremental"):
        raise ValueError("sync_type must be 'full' or 'incremental'")
    path = Path(feed_path)
    started = time.monotonic()
    checksum = file_checksum(path)

    if session.get(Merchant, cfg.merchant_id) is None:
        session.add(Merchant(id=cfg.merchant_id, name=cfg.name))
        session.commit()

    # Crashed runs must not block a merchant forever.
    stale_cutoff = utcnow() - timedelta(minutes=stale_minutes)
    for stale in session.scalars(select(IngestionRun).where(
            IngestionRun.merchant_id == cfg.merchant_id, IngestionRun.status == "RUNNING")):
        started_at = stale.started_at if stale.started_at.tzinfo else stale.started_at.replace(tzinfo=stale_cutoff.tzinfo)
        if started_at < stale_cutoff:
            stale.status, stale.error, stale.finished_at = "FAILED", "stale run (worker presumed dead)", utcnow()
    session.commit()

    run = IngestionRun(id=new_uuid(), merchant_id=cfg.merchant_id, sync_type=sync_type, status="RUNNING",
                       dry_run=dry_run, force=force, feed_checksum=checksum, feed_filename=path.name,
                       parent_run_id=parent_run_id)
    session.add(run)
    try:
        session.commit()  # the partial unique index allows only one RUNNING row per merchant
    except IntegrityError:
        session.rollback()
        raise ConcurrentRunError(f"another run is already in progress for {cfg.merchant_id}") from None

    log.info("run %s started merchant=%s sync=%s dry_run=%s", run.id, cfg.merchant_id, sync_type, dry_run)
    try:
        if not dry_run:
            dest = Path(feed_store_dir) / run.id
            dest.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dest / path.name)
            run.feed_path = str(dest / path.name)

        if session.bind.dialect.name == "postgresql":  # serialise writers across processes
            session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"catalog:{cfg.merchant_id}"})

        if not dry_run:
            last = session.scalars(
                select(IngestionRun).where(IngestionRun.merchant_id == cfg.merchant_id,
                                           IngestionRun.status == "COMPLETED")
                .order_by(IngestionRun.started_at.desc())).first()
            if last is not None and last.feed_checksum == checksum and last.sync_type == sync_type:
                run.status, run.finished_at = "SKIPPED", utcnow()
                run.counters = {"reason": "identical feed already applied", "matches_run": last.id}
                session.commit()
                return _finish(run, started)

        parsed = parse_feed(str(path), cfg)
        plan = build_plan(session, cfg, parsed.records, sync_type)
        profile = profile_feed(parsed.records)
        report = evaluate_guard(cfg.guard, parsed.stats, profile, plan.metrics, sync_type)

        run.counters = {**parsed.stats, **plan.counters, "warnings": plan.warnings}
        run.regression_report = report.to_dict()
        for q in parsed.quarantine[:max_quarantine_rows]:
            session.add(QuarantineRecord(run_id=run.id, row_number=q.row_number, raw=q.raw, errors=q.errors))

        if dry_run:
            run.status = "DRY_RUN"
        elif report.hard_failed or (report.failed and not force):
            run.status = "BLOCKED"
        else:
            apply_plan(session, run, cfg, plan)
            run.status = "COMPLETED"
        run.finished_at = utcnow()
        session.commit()
    except FeedError as exc:
        run = _fail(session, run.id, str(exc))
    except Exception as exc:  # noqa: BLE001
        log.exception("run %s crashed", run.id)
        run = _fail(session, run.id, f"{type(exc).__name__}: {exc}")
    return _finish(run, started)


def _finish(run: IngestionRun, started: float) -> IngestionRun:
    elapsed = time.monotonic() - started
    run.duration_ms = int(elapsed * 1000)
    sess = object_session(run)
    if sess is not None:
        sess.commit()
    try:
        metrics.RUNS.labels(run.merchant_id, run.status).inc()
        metrics.DURATION.labels(run.merchant_id).observe(elapsed)
        c = run.counters or {}
        metrics.RECORDS.labels(run.merchant_id, "valid").inc(c.get("rows_valid", 0))
        metrics.RECORDS.labels(run.merchant_id, "quarantined").inc(c.get("rows_quarantined", 0))
    except Exception:  # noqa: BLE001 - metrics must never fail a run
        pass
    log.info("run %s finished status=%s in %dms", run.id, run.status, run.duration_ms)
    return run
