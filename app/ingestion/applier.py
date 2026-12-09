"""Stage 5: apply a plan inside the caller's transaction, recording before/after snapshots."""
from __future__ import annotations

import copy

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ingestion.planner import Plan
from app.mapping.config import MappingConfig
from app.models import ACTIVE, DELETED, ChangeLog, IngestionRun, Item, Merchant, Product, Store, new_uuid

PRODUCT_SNAP = ["external_id", "barcode", "name", "brand", "size", "category", "image_url",
                "attributes", "content_hash", "status", "updated_run_id"]
ITEM_SNAP = ["price_minor", "currency", "available", "content_hash", "status", "updated_run_id"]


def snapshot(obj, keys: list[str]) -> dict:
    return {k: copy.deepcopy(getattr(obj, k)) for k in keys}


def apply_plan(session: Session, run: IngestionRun, cfg: MappingConfig, plan: Plan) -> None:
    mid = cfg.merchant_id
    if session.get(Merchant, mid) is None:
        session.add(Merchant(id=mid, name=cfg.name))

    stores = {s.external_id: s for s in session.scalars(select(Store).where(Store.merchant_id == mid))}
    products_by_ext: dict[str, Product] = {}
    pending: list[tuple[str, object, str, dict | None]] = []  # (type, obj, change, before)

    for op in plan.product_ops:
        if op.kind == "CREATE":
            p = Product(id=new_uuid(), merchant_id=mid, external_id=op.external_id, status=ACTIVE,
                        content_hash=op.hash, created_run_id=run.id, updated_run_id=run.id, **op.fields)
            session.add(p)
            products_by_ext[op.external_id] = p
            pending.append(("product", p, "CREATE", None))
            continue
        p = op.product
        before = snapshot(p, PRODUCT_SNAP)
        if op.kind == "DELETE":
            p.status = DELETED
        else:  # UPDATE | RESTORE | REMAP
            if op.kind == "REMAP":
                p.external_id = op.external_id
            for k, v in op.fields.items():
                setattr(p, k, v)
            p.content_hash, p.status = op.hash, ACTIVE
        p.updated_run_id = run.id
        products_by_ext[p.external_id] = p
        pending.append(("product", p, {"UPDATE": "UPDATE", "RESTORE": "RESTORE", "REMAP": "ID_REMAP", "DELETE": "DELETE"}[op.kind], before))

    for op in plan.item_ops:
        if op.kind == "CREATE":
            store = op.store or stores.get(op.store_ext)
            if store is None:
                store = Store(merchant_id=mid, external_id=op.store_ext)
                session.add(store)
            stores[op.store_ext] = store
            product = op.product or products_by_ext[op.product_ext]
            it = Item(store=store, product=product, status=ACTIVE, content_hash=op.hash,
                      updated_run_id=run.id, **op.fields)
            session.add(it)
            pending.append(("item", it, "CREATE", None))
            continue
        it = op.item
        before = snapshot(it, ITEM_SNAP)
        if op.kind == "DELETE":
            it.status = DELETED
        else:  # UPDATE | RESTORE
            for k, v in op.fields.items():
                setattr(it, k, v)
            it.content_hash, it.status = op.hash, ACTIVE
        it.updated_run_id = run.id
        pending.append(("item", it, op.kind, before))

    session.flush()  # assigns primary keys so the change log can reference them
    for etype, obj, change, before in pending:
        keys = PRODUCT_SNAP if etype == "product" else ITEM_SNAP
        session.add(ChangeLog(run_id=run.id, entity_type=etype, entity_id=str(obj.id), change_type=change,
                              before=before, after=snapshot(obj, keys)))
