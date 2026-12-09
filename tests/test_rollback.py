import pytest
from sqlalchemy import select

from app.ingestion.rollback import RollbackError, rollback_run
from app.models import ChangeLog


def test_rollback_restores_exact_previous_state(ingest, state, Session):
    ingest("freshmart", "freshmart_full_v1.csv")
    before = state("freshmart")
    run = ingest("freshmart", "freshmart_full_v2.csv")
    assert state("freshmart") != before
    with Session() as db:
        assert rollback_run(db, run.id).status == "ROLLED_BACK"
    assert state("freshmart") == before


def test_rollback_undoes_id_remap(ingest, state, Session):
    ingest("freshmart", "freshmart_full_v2.csv")
    ingest("freshmart", "freshmart_incremental.csv", "incremental")
    before = state("freshmart")
    run = ingest("freshmart", "freshmart_idchurn_full.csv")
    with Session() as db:
        rollback_run(db, run.id)
    assert state("freshmart") == before


def test_only_latest_completed_run_can_be_rolled_back(ingest, Session):
    r1 = ingest("freshmart", "freshmart_full_v1.csv")
    ingest("freshmart", "freshmart_full_v2.csv")
    with Session() as db, pytest.raises(RollbackError):
        rollback_run(db, r1.id)


def test_blocked_runs_cannot_be_rolled_back(ingest, Session):
    ingest("freshmart", "freshmart_full_v1.csv")
    blocked = ingest("freshmart", "freshmart_bad_truncated.csv")
    with Session() as db, pytest.raises(RollbackError):
        rollback_run(db, blocked.id)


def test_reapplying_after_rollback_works(ingest, Session, counts):
    ingest("freshmart", "freshmart_full_v1.csv")
    r2 = ingest("freshmart", "freshmart_full_v2.csv")
    with Session() as db:
        rollback_run(db, r2.id)
    again = ingest("freshmart", "freshmart_full_v2.csv")
    assert again.status == "COMPLETED"


def test_change_log_has_before_and_after(ingest, Session):
    ingest("freshmart", "freshmart_full_v1.csv")
    run = ingest("freshmart", "freshmart_full_v2.csv")
    with Session() as db:
        upd = db.scalars(select(ChangeLog).where(ChangeLog.run_id == run.id, ChangeLog.entity_type == "item",
                                                 ChangeLog.change_type == "UPDATE")).first()
        assert upd.before["content_hash"] != upd.after["content_hash"]
