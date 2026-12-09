# High-Level Design

## 1. Problem

Merchants (restaurants, supermarkets, pharmacies, retailers) each run different software and send catalogs in different **formats, schemas, encodings and quality levels**. The platform needs one reliable, fresh, accurate catalog, and a single bad feed must never be able to damage it.

The engineering problem is therefore not "parse a CSV". It is:

1. **Translate** many partner formats into one canonical model, *declaratively*, so a new merchant is configuration, not a rewrite.
2. **Validate** so bad rows are isolated and explained, not silently dropped or silently accepted.
3. **Protect** the live catalog from syntactically valid but catastrophic feeds.
4. **Operate** it: be able to answer *what happened to the last feed?*, retry safely, and undo.

## 2. Goals / non-goals

| Goals | Non-goals |
|---|---|
| Idempotent, re-runnable ingestion | Real-time streaming ingestion |
| Per-merchant mapping as configuration | A UI for editing mappings |
| Full and incremental sync semantics | Search/indexing, enrichment/ML classification |
| Safe-by-default (block, don't corrupt) | Multi-tenant auth and rate limiting |
| Full audit trail and rollback | Cross-merchant product matching |

## 3. System context

```mermaid
flowchart LR
    subgraph Merchants["External merchants (different formats)"]
        M1["FreshMart<br/>CSV, comma, UTF-8<br/>prices as text"]
        M2["Medico<br/>nested JSON<br/>prices in paise"]
        M3["Mercato<br/>CSV, semicolon, Latin-1<br/>EU decimals"]
    end

    subgraph Intake["Intake"]
        API["REST API<br/>POST /merchants/id/ingest"]
        CLI["CLI<br/>python -m app.cli ingest"]
    end

    subgraph Engine["Ingestion engine (app/ingestion)"]
        direction TB
        P1["1. Idempotency check<br/>feed checksum"]
        P2["2. Read + map + validate<br/>YAML mapping, transforms"]
        P3["3. Dedupe + quarantine"]
        P4["4. Plan<br/>diff vs current state, no writes"]
        P5["5. Regression guard<br/>block / pass"]
        P6["6. Apply<br/>one transaction + change log"]
        P1 --> P2 --> P3 --> P4 --> P5 --> P6
    end

    DB[("PostgreSQL<br/>merchants, stores, products, items<br/>runs, quarantine, change_log")]
    OPS["Operator<br/>runs, quarantine, approve, rollback"]
    PROM["Prometheus<br/>/metrics"]

    M1 --> API
    M2 --> API
    M3 --> CLI
    API --> P1
    CLI --> P1
    P6 --> DB
    P4 -. "reads current state" .-> DB
    P5 -. "BLOCKED: nothing written" .-> DB
    OPS --> API
    Engine --> PROM
```

## 4. The data model in one paragraph

A **Product** is *what is sold* (name, brand, barcode, size, category), identified internally by a **stable UUID** and externally by the merchant's id. An **Item** is *how that product is offered at one Store* (price in integer minor units, availability). One product can have thousands of items. A name change touches one Product row; a price change touches one Item row. Merchant IDs can change, so the UUID, not the merchant ID, is the identity everything else hangs off.

## 5. Pipeline stages

| # | Stage | Input → Output | Writes to DB? |
|---|---|---|---|
| 0 | **Admission** | merchant + file → `IngestionRun(RUNNING)` | yes (run row; DB allows one RUNNING per merchant) |
| 1 | **Idempotency** | checksum vs latest COMPLETED run → continue or `SKIPPED` | no |
| 2 | **Read / map / validate** | raw rows → `CanonicalRecord` or errors | no |
| 3 | **Dedupe / quarantine** | exact dups dropped; conflicting dups + invalid rows quarantined | quarantine rows |
| 4 | **Plan** | records + current state → CREATE/UPDATE/RESTORE/REMAP/DELETE ops | no |
| 5 | **Guard** | plan + stats → PASS / soft-fail / hard-fail | no |
| 6 | **Apply** | plan → rows + `change_log` before/after, single transaction | yes |
| 7 | **Record** | status, counters, guard report, duration, metrics | yes |

Because stage 4 never writes, **dry-run, reconciliation and the guard are the same code path as a real run**, just stopped earlier.

## 6. Failure-mode matrix

| What goes wrong at the merchant | Detected by | Outcome | Catalog changed? |
|---|---|---|---|
| A few rows have bad price / barcode / missing name | Validator | Rows quarantined with per-field reasons; rest applied | Only valid rows |
| Row has wrong column count | Reader | Quarantined as `malformed_row` | No |
| Same product+store twice, identical | Parser | Counted as `duplicates_dropped` | No |
| Same product+store twice, different values | Parser | Second one quarantined `duplicate_key_conflict` | No |
| Merchant renames/removes a column | Reader (schema-drift check) | `FAILED` with the missing column names (HTTP 422) | No |
| Feed is empty / header only | Guard (**hard**) | `BLOCKED`, cannot be forced | No |
| All prices 0 | Guard `zero_price_ratio` | `BLOCKED` (HTTP 409) | No |
| Feed truncated (one store, a fraction of rows) | Guard `catalog_size_ratio`, `delete_ratio`, `dropped_store_ratio` | `BLOCKED` | No |
| Wave of absurd price changes (x5 or /5) | Guard `extreme_price_change_ratio` | `BLOCKED` | No |
| Everything flagged out of stock | Guard `unavailable_ratio` | `BLOCKED` | No |
| Merchant re-issues every SKU | Planner barcode match | `REMAP`: UUID kept, no mass delete+create | External id only |
| Same file delivered twice | Checksum | `SKIPPED` | No |
| Two workers start the same merchant | Partial unique index | Second gets HTTP 409 | No |
| Worker dies mid-run | Stale-run reaper + single transaction | Old RUNNING marked FAILED; partial writes rolled back by the DB | No |
| Bad feed *was* applied (guard passed it) | Operator | `POST /runs/{id}/rollback` | Restored from change log |

## 7. Non-functional design

| Concern | Approach |
|---|---|
| **Correctness of money** | Integer minor units end to end. Floats never touch a price. |
| **Idempotency** | (a) whole-feed checksum, (b) content-hash diff so re-applying a feed yields zero changes. |
| **Atomicity** | Apply + change log happen in one DB transaction; a crash leaves the previous catalog intact. |
| **Safety** | Default is *block*. Hard failures cannot be overridden even with `force`. |
| **Observability** | Every run persisted with counters + guard report; quarantine and change-log are queryable; Prometheus counters/histogram. |
| **Auditability** | Original feed copied to `data/feeds/<run_id>/`; before/after snapshot per touched entity. |
| **Extensibility** | New merchant = one YAML file. New transform = one function + one test. |
| **Portability** | SQLite and PostgreSQL both run the full test suite (72 tests). |

## 8. Scaling path (what I would change at 100x)

1. **Queue the work.** API enqueues; workers ingest. Same pipeline function, different entry point.
2. **Stream the feed.** Parser yields records; planner works on chunks keyed by product, instead of holding the whole feed in memory.
3. **Set-based writes.** `COPY` validated rows into a staging table, then `INSERT … ON CONFLICT DO UPDATE` and a SQL diff. This replaces the ORM row loop, which is the measured bottleneck (see `scripts/benchmark.py`).
4. **Partition** `items` by merchant; keep `change_log` retention-bounded.
5. **Pull instead of push.** An SFTP/HTTP poller per merchant feeding the same queue.
6. **Per-merchant isolation.** Concurrency is already per merchant; add per-merchant worker concurrency limits and priorities.
