"""Stage 3: diff the validated feed against current state and produce an *unapplied* plan.

Nothing here writes. That is what makes dry-runs, reconciliation, and the regression guard
possible: we can look at exactly what would change before deciding whether to let it.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain import CanonicalRecord, item_fields, product_fields, stable_hash
from app.mapping.config import MappingConfig
from app.models import ACTIVE, DELETED, Item, Product, Store

_PCOUNT = {"CREATE": "created", "UPDATE": "updated", "RESTORE": "restored", "REMAP": "remapped", "DELETE": "deleted"}
_ICOUNT = {"CREATE": "created", "UPDATE": "updated", "RESTORE": "restored", "DELETE": "deleted"}


@dataclass
class ProductOp:
    kind: str  # CREATE | UPDATE | RESTORE | REMAP | DELETE
    external_id: str
    fields: dict | None = None
    hash: str | None = None
    product: Product | None = None


@dataclass
class ItemOp:
    kind: str  # CREATE | UPDATE | RESTORE | DELETE
    store_ext: str
    product_ext: str
    fields: dict | None = None
    hash: str | None = None
    item: Item | None = None
    store: Store | None = None
    product: Product | None = None


@dataclass
class Plan:
    product_ops: list[ProductOp] = field(default_factory=list)
    item_ops: list[ItemOp] = field(default_factory=list)
    counters: dict = field(default_factory=dict)
    metrics: dict = field(default_factory=dict)
    warnings: dict = field(default_factory=dict)


def build_plan(session: Session, cfg: MappingConfig, records: list[CanonicalRecord], sync_type: str) -> Plan:
    mid, full, g = cfg.merchant_id, sync_type == "full", cfg.guard
    plan, c = Plan(), Counter()

    existing_products = {p.external_id: p for p in session.scalars(select(Product).where(Product.merchant_id == mid))}
    product_by_id = {p.id: p for p in existing_products.values()}
    stores = {s.external_id: s for s in session.scalars(select(Store).where(Store.merchant_id == mid))}
    store_by_id = {s.id: s for s in stores.values()}
    existing_items = {
        (i.store_id, i.product_id): i
        for i in session.scalars(select(Item).join(Store, Item.store_id == Store.id).where(Store.merchant_id == mid))
    }
    prev_active_items = [i for i in existing_items.values() if i.status == ACTIVE]

    active = [r for r in records if not r.is_delete]
    deletes = [r for r in records if r.is_delete]

    # ---- products -------------------------------------------------------------------------
    feed_products: dict[str, tuple[dict, str]] = {}
    attr_conflicts = 0
    for r in active:
        pf = product_fields(r)
        h = stable_hash(pf)
        if r.product_external_id not in feed_products:
            feed_products[r.product_external_id] = (pf, h)
        elif feed_products[r.product_external_id][1] != h:
            attr_conflicts += 1  # same product described differently by different stores: first wins

    feed_ext = set(feed_products)
    by_barcode: dict[str, list[Product]] = defaultdict(list)
    for p in existing_products.values():
        if p.status == ACTIVE and p.barcode:
            by_barcode[p.barcode].append(p)

    barcode_to_ext: dict[str, set[str]] = defaultdict(set)
    for ext, (pf, _) in feed_products.items():
        if pf["barcode"]:
            barcode_to_ext[pf["barcode"]].add(ext)
    barcode_collisions = sum(1 for s in barcode_to_ext.values() if len(s) > 1)

    claimed: set[str] = set()
    product_for_ext: dict[str, Product | None] = {}
    for ext, (pf, h) in feed_products.items():
        p = existing_products.get(ext)
        if p is not None:
            product_for_ext[ext] = p
            if p.status == DELETED:
                plan.product_ops.append(ProductOp("RESTORE", ext, pf, h, p))
            elif p.content_hash != h:
                plan.product_ops.append(ProductOp("UPDATE", ext, pf, h, p))
            else:
                c["products_unchanged"] += 1
            continue
        # Unknown external id: is it the same product under a new id (ID churn)? Match on barcode.
        cand = None
        if pf["barcode"]:
            matches = [x for x in by_barcode.get(pf["barcode"], []) if x.external_id not in feed_ext and x.id not in claimed]
            if len(matches) == 1:
                cand = matches[0]
        if cand is not None:
            claimed.add(cand.id)
            product_for_ext[ext] = cand
            plan.product_ops.append(ProductOp("REMAP", ext, pf, h, cand))
        else:
            product_for_ext[ext] = None
            plan.product_ops.append(ProductOp("CREATE", ext, pf, h))

    if full:
        for p in existing_products.values():
            if p.status == ACTIVE and p.external_id not in feed_ext and p.id not in claimed:
                plan.product_ops.append(ProductOp("DELETE", p.external_id, product=p))

    # ---- items ----------------------------------------------------------------------------
    matched: set[int] = set()
    matched_active = extreme = price_changes = 0
    for r in active:
        store = stores.get(r.store_external_id)
        p = product_for_ext[r.product_external_id]
        fields = item_fields(r)
        h = stable_hash(fields)
        item = existing_items.get((store.id, p.id)) if (store and p) else None
        base = dict(store_ext=r.store_external_id, product_ext=r.product_external_id, fields=fields, hash=h, store=store, product=p)
        if item is None:
            plan.item_ops.append(ItemOp("CREATE", **base))
            continue
        matched.add(item.id)
        if item.status == DELETED:
            plan.item_ops.append(ItemOp("RESTORE", item=item, **base))
        elif item.content_hash != h:
            plan.item_ops.append(ItemOp("UPDATE", item=item, **base))
            matched_active += 1
            old, new = item.price_minor, fields["price_minor"]
            if old != new:
                price_changes += 1
                if old > 0 and (new == 0 or new / old > g.extreme_price_factor or new / old < 1 / g.extreme_price_factor):
                    extreme += 1
        else:
            c["items_unchanged"] += 1
            matched_active += 1

    if full:
        for item in prev_active_items:
            if item.id not in matched:
                plan.item_ops.append(ItemOp(
                    "DELETE", store_ext=store_by_id[item.store_id].external_id,
                    product_ext=product_by_id[item.product_id].external_id, item=item))
    else:  # incremental: only explicit delete flags remove anything
        for r in deletes:
            store, p = stores.get(r.store_external_id), existing_products.get(r.product_external_id)
            item = existing_items.get((store.id, p.id)) if (store and p) else None
            if item is not None and item.status == ACTIVE:
                plan.item_ops.append(ItemOp("DELETE", store_ext=r.store_external_id, product_ext=r.product_external_id, item=item))
            else:
                c["delete_noop"] += 1

    # ---- stores ---------------------------------------------------------------------------
    prev_active_stores = {store_by_id[i.store_id].external_id for i in prev_active_items}
    feed_stores = {r.store_external_id for r in active}
    dropped = sorted(prev_active_stores - feed_stores) if full else []

    for op in plan.product_ops:
        c[f"products_{_PCOUNT[op.kind]}"] += 1
    for op in plan.item_ops:
        c[f"items_{_ICOUNT[op.kind]}"] += 1
    c["price_changes"] = price_changes

    plan.counters = dict(c)
    plan.metrics = {
        "prev_active_items": len(prev_active_items),
        "feed_items": len(active),
        "planned_item_deletes": sum(1 for o in plan.item_ops if o.kind == "DELETE"),
        "prev_store_count": len(prev_active_stores),
        "dropped_stores": dropped,
        "matched_items": matched_active,
        "extreme_price_changes": extreme,
    }
    plan.warnings = {"product_attribute_conflicts": attr_conflicts, "barcode_collisions": barcode_collisions}
    return plan
