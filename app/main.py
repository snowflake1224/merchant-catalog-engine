"""FastAPI service. Start with:  uvicorn app.main:create_app --factory"""
from __future__ import annotations

import logging
import shutil
import tempfile
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import init_db, make_engine, make_session_factory
from app.ingestion.pipeline import ConcurrentRunError, run_ingestion
from app.ingestion.rollback import RollbackError, rollback_run
from app.mapping.config import load_mappings
from app.models import ACTIVE, ChangeLog, IngestionRun, Item, Product, QuarantineRecord, Store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

STATUS_CODE = {"COMPLETED": 200, "DRY_RUN": 200, "SKIPPED": 200, "BLOCKED": 409, "FAILED": 422}


def run_to_dict(r: IngestionRun) -> dict:
    return {
        "run_id": r.id, "merchant_id": r.merchant_id, "sync_type": r.sync_type, "status": r.status,
        "dry_run": r.dry_run, "forced": r.force, "feed_filename": r.feed_filename,
        "feed_checksum": r.feed_checksum, "parent_run_id": r.parent_run_id, "counters": r.counters,
        "regression_report": r.regression_report, "error": r.error, "duration_ms": r.duration_ms,
        "started_at": r.started_at.isoformat() if r.started_at else None,
        "finished_at": r.finished_at.isoformat() if r.finished_at else None,
    }


def product_to_dict(p: Product) -> dict:
    return {"id": p.id, "external_id": p.external_id, "barcode": p.barcode, "name": p.name, "brand": p.brand,
            "size": p.size, "category": p.category, "image_url": p.image_url, "attributes": p.attributes,
            "status": p.status}


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    engine = make_engine(settings.database_url)
    init_db(engine)
    SessionLocal = make_session_factory(engine)
    mappings = load_mappings(settings.mappings_dir)

    app = FastAPI(title="Merchant Catalog Integration Engine", version="1.0.0",
                  description="Ingest, validate, guard and version merchant catalog feeds.")

    def get_db():
        with SessionLocal() as session:
            yield session

    def cfg_for(merchant_id: str):
        if merchant_id not in mappings:
            raise HTTPException(404, f"no mapping configured for merchant {merchant_id!r}")
        return mappings[merchant_id]

    def run_or_404(db: Session, run_id: str) -> IngestionRun:
        run = db.get(IngestionRun, run_id)
        if run is None:
            raise HTTPException(404, "run not found")
        return run

    @app.get("/health")
    def health(db: Session = Depends(get_db)):
        db.execute(select(1))
        return {"status": "ok", "merchants_configured": sorted(mappings)}

    @app.get("/metrics")
    def prometheus():
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/merchants")
    def list_merchants():
        return [{"merchant_id": c.merchant_id, "name": c.name, "format": c.format, "currency": c.currency}
                for c in mappings.values()]

    @app.post("/merchants/{merchant_id}/ingest", summary="Upload a feed and run the ingestion pipeline")
    def ingest(
        merchant_id: str,
        file: UploadFile = File(...),
        sync_type: Literal["full", "incremental"] = "full",
        dry_run: bool = Query(False, description="Plan and guard only; change nothing (reconciliation)."),
        force: bool = Query(False, description="Override soft guard failures (hard failures cannot be overridden)."),
        db: Session = Depends(get_db),
    ):
        cfg = cfg_for(merchant_id)
        suffix = Path(file.filename or "feed").suffix
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            shutil.copyfileobj(file.file, tmp)
        # Keep the client's filename for audit purposes
        named = Path(tmp.name).with_name(Path(file.filename or "feed").name)
        Path(tmp.name).replace(named)
        try:
            run = run_ingestion(db, cfg, named, sync_type, dry_run=dry_run, force=force,
                                feed_store_dir=settings.feed_store_dir, stale_minutes=settings.stale_run_minutes,
                                max_quarantine_rows=settings.max_quarantine_rows_persisted)
        except ConcurrentRunError as exc:
            raise HTTPException(409, str(exc)) from exc
        finally:
            named.unlink(missing_ok=True)
        return JSONResponse(run_to_dict(run), status_code=STATUS_CODE.get(run.status, 200))

    @app.get("/merchants/{merchant_id}/runs")
    def list_runs(merchant_id: str, limit: int = Query(20, le=200), db: Session = Depends(get_db)):
        cfg_for(merchant_id)
        rows = db.scalars(select(IngestionRun).where(IngestionRun.merchant_id == merchant_id)
                          .order_by(IngestionRun.started_at.desc()).limit(limit))
        return [run_to_dict(r) for r in rows]

    @app.get("/runs/{run_id}")
    def get_run(run_id: str, db: Session = Depends(get_db)):
        return run_to_dict(run_or_404(db, run_id))

    @app.get("/runs/{run_id}/quarantine", summary="Rows rejected by validation, with per-field reasons")
    def quarantine(run_id: str, limit: int = Query(100, le=1000), db: Session = Depends(get_db)):
        run_or_404(db, run_id)
        rows = db.scalars(select(QuarantineRecord).where(QuarantineRecord.run_id == run_id)
                          .order_by(QuarantineRecord.row_number).limit(limit))
        return [{"row_number": q.row_number, "raw": q.raw, "errors": q.errors} for q in rows]

    @app.get("/runs/{run_id}/changes", summary="Audit trail: before/after for every entity the run touched")
    def changes(run_id: str, limit: int = Query(100, le=1000), db: Session = Depends(get_db)):
        run_or_404(db, run_id)
        rows = db.scalars(select(ChangeLog).where(ChangeLog.run_id == run_id).order_by(ChangeLog.id).limit(limit))
        return [{"entity_type": c.entity_type, "entity_id": c.entity_id, "change": c.change_type,
                 "before": c.before, "after": c.after} for c in rows]

    @app.post("/runs/{run_id}/approve", summary="Operator override of a BLOCKED run (re-runs the stored feed with force)")
    def approve(run_id: str, db: Session = Depends(get_db)):
        run = run_or_404(db, run_id)
        if run.status != "BLOCKED":
            raise HTTPException(409, f"only BLOCKED runs can be approved (this one is {run.status})")
        if (run.regression_report or {}).get("hard_failed"):
            raise HTTPException(409, "hard guard failures (e.g. an empty feed) cannot be overridden")
        if not run.feed_path or not Path(run.feed_path).exists():
            raise HTTPException(410, "the stored feed copy is no longer available")
        try:
            new = run_ingestion(db, cfg_for(run.merchant_id), run.feed_path, run.sync_type, force=True,
                                parent_run_id=run.id, feed_store_dir=settings.feed_store_dir)
        except ConcurrentRunError as exc:
            raise HTTPException(409, str(exc)) from exc
        if new.status == "COMPLETED":
            run.status = "OVERRIDDEN"
            db.commit()
        return JSONResponse(run_to_dict(new), status_code=STATUS_CODE.get(new.status, 200))

    @app.post("/runs/{run_id}/rollback", summary="Undo the latest COMPLETED run for a merchant")
    def rollback(run_id: str, db: Session = Depends(get_db)):
        try:
            return run_to_dict(rollback_run(db, run_id))
        except RollbackError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/merchants/{merchant_id}/stats")
    def stats(merchant_id: str, db: Session = Depends(get_db)):
        cfg_for(merchant_id)
        n = lambda q: db.scalar(q) or 0  # noqa: E731
        return {
            "merchant_id": merchant_id,
            "stores": n(select(func.count(Store.id)).where(Store.merchant_id == merchant_id)),
            "active_products": n(select(func.count(Product.id)).where(Product.merchant_id == merchant_id, Product.status == ACTIVE)),
            "active_items": n(select(func.count(Item.id)).join(Store, Item.store_id == Store.id)
                              .where(Store.merchant_id == merchant_id, Item.status == ACTIVE)),
            "last_run": next((run_to_dict(r) for r in db.scalars(
                select(IngestionRun).where(IngestionRun.merchant_id == merchant_id)
                .order_by(IngestionRun.started_at.desc()).limit(1))), None),
        }

    @app.get("/merchants/{merchant_id}/products")
    def products(merchant_id: str, status: str = ACTIVE, barcode: str | None = None,
                 limit: int = Query(50, le=500), offset: int = 0, db: Session = Depends(get_db)):
        cfg_for(merchant_id)
        q = select(Product).where(Product.merchant_id == merchant_id, Product.status == status)
        if barcode:
            q = q.where(Product.barcode == barcode)
        return [product_to_dict(p) for p in db.scalars(q.order_by(Product.external_id).limit(limit).offset(offset))]

    @app.get("/products/{product_id}", summary="One product plus every store that offers it")
    def product(product_id: str, db: Session = Depends(get_db)):
        p = db.get(Product, product_id)
        if p is None:
            raise HTTPException(404, "product not found")
        items = db.execute(select(Item, Store.external_id).join(Store, Item.store_id == Store.id)
                           .where(Item.product_id == product_id, Item.status == ACTIVE)).all()
        return {**product_to_dict(p), "items": [
            {"store": ext, "price_minor": i.price_minor, "currency": i.currency, "available": i.available}
            for i, ext in items]}

    return app
