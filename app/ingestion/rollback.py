"""Undo a completed run by replaying its change log in reverse."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ChangeLog, IngestionRun, Item, Product, utcnow


class RollbackError(Exception):
    pass


def rollback_run(session: Session, run_id: str) -> IngestionRun:
    run = session.get(IngestionRun, run_id)
    if run is None:
        raise RollbackError("run not found")
    if run.status != "COMPLETED":
        raise RollbackError(f"only COMPLETED runs can be rolled back (this one is {run.status})")
    latest = session.scalars(
        select(IngestionRun).where(IngestionRun.merchant_id == run.merchant_id, IngestionRun.status == "COMPLETED")
        .order_by(IngestionRun.started_at.desc(), IngestionRun.id)
    ).first()
    if latest.id != run.id:
        raise RollbackError("only the most recent COMPLETED run for a merchant can be rolled back; "
                            "roll back newer runs first")

    logs = session.scalars(select(ChangeLog).where(ChangeLog.run_id == run_id).order_by(ChangeLog.id.desc())).all()
    for log in logs:
        model = Product if log.entity_type == "product" else Item
        obj = session.get(model, log.entity_id if model is Product else int(log.entity_id))
        if obj is None:
            continue
        if log.change_type == "CREATE":
            session.delete(obj)
            session.flush()
        else:
            for k, v in (log.before or {}).items():
                setattr(obj, k, v)
    run.status = "ROLLED_BACK"
    run.finished_at = utcnow()
    session.commit()
    return run
