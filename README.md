# Merchant Catalog Integration Engine

A Python service that onboards **external merchants with inconsistent product feeds**, maps them into **one canonical Catalog → Product → Item model**, validates and de-duplicates the data, and **refuses to apply feeds that look like merchant-side accidents** (all prices zero, half the catalog missing, a renamed column). Every run is audited, idempotent, dry-runnable, and reversible.

> Built as a portfolio project for an *Integrations Engineer / Applications Developer* role on a marketplace **catalog-ingestion team**. It is inspired by publicly documented catalog-ingestion concepts (declarative partner mappers, full vs incremental sync, external-ID churn, regression detection). It is **not** a recreation of any company's proprietary system.

**Stack:** Python 3.12 · FastAPI · SQLAlchemy 2 · PostgreSQL (SQLite for zero-setup) · pandas · pydantic v2 · pytest · Docker · GitHub Actions · Prometheus metrics

---

## What it demonstrates

| Capability | Where |
|---|---|
| Three merchants, three shapes: comma CSV, nested JSON in paise, semicolon/Latin-1 CSV with European decimals | `merchants/*.yaml` |
| Declarative per-merchant mapping + shared, unit-tested transforms | `app/mapping/` |
| Canonical validation (GS1 barcode checksum, money as integer minor units) | `app/domain.py` |
| Quarantine instead of silent drops; per-field error reasons | `app/ingestion/parser.py` |
| Exact-duplicate dropping and conflicting-duplicate quarantine | `app/ingestion/parser.py` |
| Full vs incremental sync (incremental never deletes by omission) | `app/ingestion/planner.py` |
| **Regression guard** (9 checks, soft vs hard) | `app/ingestion/guard.py` |
| **External-ID churn** recovered by barcode, internal UUID preserved | `app/ingestion/planner.py` |
| Idempotency by feed checksum; idempotent diff-based apply | `app/ingestion/pipeline.py` |
| Dry-run / reconciliation, operator approve, **rollback** from change log | `app/ingestion/rollback.py`, `app/main.py` |
| One-run-per-merchant enforced by the database + advisory lock | `app/models.py`, `pipeline.py` |
| Observability: run history, quarantine API, Prometheus `/metrics` | `app/main.py`, `app/metrics.py` |

---

## Quick start

### Option A — local, zero setup (SQLite)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt

python scripts/generate_sample_feeds.py     # deterministic sample feeds (already committed)
python -m app.cli demo --reset              # 13-step scripted scenario, ~2 seconds
python -m pytest                            # 72 tests
uvicorn app.main:create_app --factory --reload
# -> http://localhost:8000/docs  (interactive API)
```

### Option B — Docker (API + PostgreSQL)

```bash
docker compose up --build
# API:      http://localhost:8000/docs
# Postgres: localhost:5432  (user/pass/db = catalog)
docker compose exec api python -m app.cli demo --reset
```

### Option C — local app, your own PostgreSQL

```bash
export CATALOG_DATABASE_URL=postgresql+psycopg://catalog:catalog@localhost:5432/catalog
python -m app.cli demo --reset
uvicorn app.main:create_app --factory
# run the test suite against Postgres too:
TEST_DATABASE_URL=postgresql+psycopg://catalog:catalog@localhost:5432/catalog_test python -m pytest
```

Shortcuts live in the `Makefile` (`make demo`, `make test`, `make run`, `make up`, `make bench`).

---

## Try it with curl

```bash
# 1. Onboard a merchant (dirty data: 6 rows will be quarantined)
curl -F file=@sample_data/freshmart_full_v1.csv "localhost:8000/merchants/freshmart/ingest?sync_type=full"

# 2. Same file again -> {"status":"SKIPPED"} (idempotent)

# 3. A disaster feed: every price is 0  -> HTTP 409, status BLOCKED, catalog untouched
curl -i -F file=@sample_data/freshmart_bad_zero_prices.csv "localhost:8000/merchants/freshmart/ingest"

# 4. Why was it blocked? Which rows were rejected?
curl localhost:8000/merchants/freshmart/runs | jq '.[0].regression_report.checks'
curl localhost:8000/runs/<run_id>/quarantine

# 5. Reconcile without changing anything
curl -F file=@sample_data/freshmart_full_v2.csv "localhost:8000/merchants/freshmart/ingest?dry_run=true"

# 6. Operator decides a BLOCKED feed is actually legitimate -> re-run it with force
curl -X POST localhost:8000/runs/<blocked_run_id>/approve

# 7. Changed our mind -> undo the latest completed run
curl -X POST localhost:8000/runs/<run_id>/rollback

# 8. Inspect
curl localhost:8000/merchants/freshmart/stats
curl "localhost:8000/merchants/freshmart/products?limit=3"
curl localhost:8000/products/<product_uuid>        # product + every store's price/availability
```

HTTP status semantics: `200` COMPLETED / DRY_RUN / SKIPPED · `409` BLOCKED by the guard (or another run in progress) · `422` FAILED (unusable feed, e.g. schema drift) · `404` unknown merchant.

## CLI

```bash
python -m app.cli merchants
python -m app.cli ingest freshmart sample_data/freshmart_full_v1.csv --sync full [--dry-run] [--force]
python -m app.cli runs --merchant freshmart
python -m app.cli quarantine <run_id>
python -m app.cli report <run_id>          # full JSON incl. every guard check
python -m app.cli rollback <run_id>
```
Exit code is `0` for COMPLETED/DRY_RUN/SKIPPED and non-zero otherwise, so it drops straight into cron/Airflow/CI.

---

## What the demo shows

```
1. Onboard FreshMart (CSV, dirty data)      COMPLETED   613 items created, 6 rows quarantined, 1 exact duplicate dropped
2. Same feed again                          SKIPPED     identical checksum already applied
3. Next full sync (v2)                      COMPLETED   500 items unchanged despite re-formatted source, 84 updated, 29 deleted
4. Incremental                              COMPLETED   6 price changes, 4 flagged deletions; nothing else touched
5. DISASTER A: all prices 0                 BLOCKED     zero_price_ratio = 1.0, extreme_price_change_ratio = 1.0
6. DISASTER B: truncated to one store       BLOCKED     catalog_size_ratio 0.07, dropped_store_ratio 0.67, delete_ratio 0.93
7. DISASTER C: column renamed               FAILED      schema drift: required column 'mrp' missing
8. DISASTER D: header-only feed (+force)    BLOCKED     hard failure: cannot be overridden
9. ID-churn feed, dry-run                   DRY_RUN     235 products would be remapped, 0 created
10. Apply it                                COMPLETED   internal UUIDs preserved for 235/235 products
11. Roll back                               ROLLED_BACK previous external IDs restored
12-13. Medico (JSON) and Mercato (EU CSV)   COMPLETED   same canonical model
```

---

## Project layout

```
app/
  main.py            FastAPI app factory + endpoints
  cli.py / demo.py   operator CLI and scripted scenario
  config.py db.py models.py metrics.py
  domain.py          CanonicalRecord, GTIN check, stable hashing
  mapping/           config.py (YAML schema) · transforms.py · mapper.py
  ingestion/         readers · parser · planner · guard · applier · rollback · pipeline
merchants/           one YAML mapping per merchant (the "integration")
sample_data/         generated feeds + manifest.json (ground truth for tests)
scripts/             generate_sample_feeds.py · benchmark.py
tests/               72 tests: transforms, mapping, ingestion, guard, rollback, concurrency, API, CLI
docs/                HLD · LLD · design decisions · operations runbook · resume & interview notes
```

## Partner Onboarding and Operations Runbook

Compact operator checklist. Full detail lives in [`docs/OPERATIONS.md`](docs/OPERATIONS.md).

1. **Add a new merchant configuration.** Create `merchants/<merchant_id>.yaml` with source format, field mappings, and transforms. Confirm it appears in `python -m app.cli merchants`.
2. **Map an unfamiliar CSV/JSON schema.** Point each required canonical field at a source path or transform; cover encodings (UTF-8 / Latin-1), decimal locales, money units (major vs paise), and enum stock values. Unit-test new transforms in `tests/test_transforms.py`.
3. **Run a dry-run reconciliation.** `python -m app.cli ingest <merchant> <feed> --sync full --dry-run` (or `?dry_run=true` on the HTTP ingest endpoint). Inspect planned creates / updates / deletes without writing the live catalog.
4. **Understand regression guard failures.** Read `regression_report.checks` on the run (`python -m app.cli report <run_id>` or `GET /runs/<id>`). Soft failures can be overridden with `--force` / approve; hard failures (e.g. empty feed) cannot.
5. **Review quarantined records.** `python -m app.cli quarantine <run_id>` or `GET /runs/<id>/quarantine` for per-row, per-field rejection reasons to send back to a partner.
6. **Approve and roll back feeds.** Soft-blocked run: `POST /runs/<id>/approve` then re-ingest with force. Undo the latest completed apply: `python -m app.cli rollback <run_id>` (change-log reverse; latest run only).
7. **Troubleshoot failed ingestion.** Check HTTP status (`409` BLOCKED, `422` FAILED schema drift), run history (`python -m app.cli runs --merchant <id>`), stored feed copy under `data/feeds/`, and Prometheus `/metrics`. Re-run the same bytes to confirm checksum idempotency (`SKIPPED`).

## Documentation

| Doc | Contents |
|---|---|
| [docs/HLD.md](docs/HLD.md) | Architecture, data flow, failure-mode matrix, scaling path |
| [docs/LLD.md](docs/LLD.md) | Class / ER / sequence / state diagrams, algorithms, mapping DSL, API reference |
| [docs/DESIGN_DECISIONS.md](docs/DESIGN_DECISIONS.md) | Why each choice was made, trade-offs, honest limitations |
| [docs/OPERATIONS.md](docs/OPERATIONS.md) | On-call runbook, **how to onboard a new merchant**, metrics |
| [docs/RESUME_AND_INTERVIEW.md](docs/RESUME_AND_INTERVIEW.md) | Resume bullets, talking points, likely questions |

## Configuration

| Env var | Default | Meaning |
|---|---|---|
| `CATALOG_DATABASE_URL` | `sqlite:///./catalog.db` | SQLAlchemy URL |
| `CATALOG_MAPPINGS_DIR` | `merchants` | where `*.yaml` mappings live |
| `CATALOG_FEED_STORE_DIR` | `data/feeds` | audit copy of every applied/blocked feed |
| `CATALOG_STALE_RUN_MINUTES` | `30` | a RUNNING row older than this is considered dead |

## Known limitations (deliberate scope cuts)

- Ingestion runs synchronously inside the request/CLI call; production would put a queue (Celery/SQS) in front.
- The applier uses ORM row-by-row writes (clear and auditable, but the bottleneck: see `scripts/benchmark.py`). The scaling path is bulk `COPY` into staging tables plus set-based upserts.
- No authentication, no Alembic migrations (`create_all` at startup), no SFTP poller: all noted in the docs as the next steps.
- `price_unit: major` assumes a 2-decimal currency.
