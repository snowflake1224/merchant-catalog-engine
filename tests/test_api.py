import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.conftest import ROOT, SAMPLE


@pytest.fixture()
def client(tmp_path):
    import os
    from app.db import drop_db, make_engine
    url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'api.db'}"
    drop_db(make_engine(url))
    s = Settings(database_url=url, mappings_dir=str(ROOT / "merchants"),
                 feed_store_dir=str(tmp_path / "feeds"))
    return TestClient(create_app(s))


def upload(client, merchant, name, **params):
    with open(SAMPLE / name, "rb") as fh:
        return client.post(f"/merchants/{merchant}/ingest", params=params, files={"file": (name, fh)})


def test_health_and_merchants(client):
    assert client.get("/health").json()["status"] == "ok"
    assert {m["merchant_id"] for m in client.get("/merchants").json()} == {"freshmart", "medico", "mercato"}


def test_ingest_stats_products_and_quarantine(client):
    r = upload(client, "freshmart", "freshmart_full_v1.csv")
    assert r.status_code == 200 and r.json()["status"] == "COMPLETED"
    run_id = r.json()["run_id"]
    assert client.get("/merchants/freshmart/stats").json()["active_items"] == 613
    q = client.get(f"/runs/{run_id}/quarantine").json()
    assert len(q) == 6 and all(row["errors"] for row in q)
    prods = client.get("/merchants/freshmart/products", params={"limit": 2}).json()
    detail = client.get(f"/products/{prods[0]['id']}").json()
    assert detail["items"] and {"store", "price_minor", "available"} <= set(detail["items"][0])


def test_http_status_codes_reflect_outcomes(client):
    upload(client, "freshmart", "freshmart_full_v1.csv")
    assert upload(client, "freshmart", "freshmart_full_v1.csv").json()["status"] == "SKIPPED"
    assert upload(client, "freshmart", "freshmart_bad_truncated.csv").status_code == 409
    assert upload(client, "freshmart", "freshmart_bad_schema_drift.csv").status_code == 422
    assert upload(client, "nobody", "freshmart_full_v1.csv").status_code == 404


def test_approve_blocked_run_then_rollback(client):
    upload(client, "freshmart", "freshmart_full_v1.csv")
    blocked = upload(client, "freshmart", "freshmart_bad_truncated.csv").json()
    assert blocked["status"] == "BLOCKED"
    approved = client.post(f"/runs/{blocked['run_id']}/approve")
    assert approved.status_code == 200 and approved.json()["status"] == "COMPLETED"
    assert client.get(f"/runs/{blocked['run_id']}").json()["status"] == "OVERRIDDEN"
    assert client.get("/merchants/freshmart/stats").json()["active_items"] == 40
    rb = client.post(f"/runs/{approved.json()['run_id']}/rollback")
    assert rb.status_code == 200 and rb.json()["status"] == "ROLLED_BACK"
    assert client.get("/merchants/freshmart/stats").json()["active_items"] == 613


def test_hard_blocked_run_cannot_be_approved(client):
    upload(client, "freshmart", "freshmart_full_v1.csv")
    blocked = upload(client, "freshmart", "freshmart_bad_empty.csv").json()
    assert client.post(f"/runs/{blocked['run_id']}/approve").status_code == 409


def test_dry_run_endpoint(client):
    upload(client, "freshmart", "freshmart_full_v1.csv")
    r = upload(client, "freshmart", "freshmart_full_v2.csv", dry_run="true")
    assert r.json()["status"] == "DRY_RUN"
    assert client.get("/merchants/freshmart/stats").json()["active_items"] == 613


def test_metrics_endpoint(client):
    upload(client, "mercato", "mercato_full_v1.csv")
    assert "catalog_ingestion_runs_total" in client.get("/metrics").text
