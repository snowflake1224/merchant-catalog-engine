import json
import os
import sys
from pathlib import Path

import pytest
from sqlalchemy import func, select

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from app.db import drop_db, init_db, make_engine, make_session_factory  # noqa: E402
from app.ingestion.pipeline import run_ingestion  # noqa: E402
from app.mapping.config import load_mappings  # noqa: E402
from app.models import ACTIVE, Item, Product, Store  # noqa: E402

SAMPLE = ROOT / "sample_data"


@pytest.fixture(scope="session", autouse=True)
def _sample_data():
    if not (SAMPLE / "manifest.json").exists():
        from generate_sample_feeds import generate
        generate(SAMPLE)


@pytest.fixture(scope="session")
def manifest():
    return json.loads((SAMPLE / "manifest.json").read_text())


@pytest.fixture(scope="session")
def cfgs():
    return load_mappings(ROOT / "merchants")


def _test_url(tmp_path) -> str:
    """Set TEST_DATABASE_URL=postgresql+psycopg://... to run the whole suite against PostgreSQL."""
    return os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'test.db'}"


@pytest.fixture()
def Session(tmp_path):
    engine = make_engine(_test_url(tmp_path))
    drop_db(engine)
    init_db(engine)
    return make_session_factory(engine)


@pytest.fixture()
def ingest(Session, cfgs, tmp_path):
    def _go(merchant, filename, sync="full", **kw):
        path = filename if Path(str(filename)).is_absolute() else SAMPLE / filename
        with Session() as db:
            return run_ingestion(db, cfgs[merchant], path, sync, feed_store_dir=str(tmp_path / "feeds"), **kw)
    return _go


@pytest.fixture()
def counts(Session):
    def _c(merchant):
        with Session() as db:
            p = db.scalar(select(func.count()).select_from(Product).where(Product.merchant_id == merchant, Product.status == ACTIVE))
            i = db.scalar(select(func.count()).select_from(Item).join(Store, Item.store_id == Store.id)
                          .where(Store.merchant_id == merchant, Item.status == ACTIVE))
            return p, i
    return _c


@pytest.fixture()
def state(Session):
    """Full comparable snapshot of a merchant's catalog (for equality assertions)."""
    def _s(merchant):
        with Session() as db:
            prods = {p.id: (p.external_id, p.name, p.barcode, p.status, p.content_hash)
                     for p in db.scalars(select(Product).where(Product.merchant_id == merchant))}
            items = {(i.store_id, i.product_id): (i.price_minor, i.available, i.status)
                     for i in db.scalars(select(Item).join(Store, Item.store_id == Store.id).where(Store.merchant_id == merchant))}
            return prods, items
    return _s
