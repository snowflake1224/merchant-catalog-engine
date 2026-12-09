import pytest

from app.ingestion.pipeline import ConcurrentRunError, run_ingestion
from app.models import IngestionRun, Merchant, utcnow
from datetime import timedelta


def test_second_concurrent_run_for_same_merchant_is_rejected(Session, cfgs, tmp_path):
    from tests.conftest import SAMPLE
    with Session() as db:
        db.add(Merchant(id="mercato", name="Mercato Europa"))
        db.commit()
        db.add(IngestionRun(id="held", merchant_id="mercato", sync_type="full", status="RUNNING", feed_checksum="x"))
        db.commit()
    with Session() as db, pytest.raises(ConcurrentRunError):
        run_ingestion(db, cfgs["mercato"], SAMPLE / "mercato_full_v1.csv", feed_store_dir=str(tmp_path))


def test_other_merchants_are_not_blocked(Session, cfgs, tmp_path):
    from tests.conftest import SAMPLE
    with Session() as db:
        db.add(Merchant(id="mercato", name="Mercato Europa"))
        db.commit()
        db.add(IngestionRun(id="held", merchant_id="mercato", sync_type="full", status="RUNNING", feed_checksum="x"))
        db.commit()
    with Session() as db:
        assert run_ingestion(db, cfgs["medico"], SAMPLE / "medico_full_v1.json", feed_store_dir=str(tmp_path)).status == "COMPLETED"


def test_stale_running_row_is_reaped(Session, cfgs, tmp_path):
    from tests.conftest import SAMPLE
    with Session() as db:
        db.add(Merchant(id="mercato", name="Mercato Europa"))
        db.commit()
        db.add(IngestionRun(id="dead", merchant_id="mercato", sync_type="full", status="RUNNING", feed_checksum="x",
                            started_at=utcnow() - timedelta(hours=2)))
        db.commit()
    with Session() as db:
        assert run_ingestion(db, cfgs["mercato"], SAMPLE / "mercato_full_v1.csv", feed_store_dir=str(tmp_path)).status == "COMPLETED"
        assert db.get(IngestionRun, "dead").status == "FAILED"
