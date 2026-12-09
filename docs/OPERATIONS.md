# Operations Runbook

## Onboard a new merchant (the main job of an integrations engineer)

1. **Get a sample feed** and note: format, delimiter, encoding, id columns, how price/stock/delete are expressed, one row per product-per-store or nested?
2. **Create `merchants/<id>.yaml`** (copy the closest existing one; see `docs/LLD.md` section 10). Start with `store_id`, `product_id`, `name`, `price`, `available`.
3. **Validate the config loads:** `python -m app.cli merchants` (unknown transforms and missing mandatory fields fail here).
4. **Dry-run the real sample:** `python -m app.cli ingest <id> sample.csv --dry-run`, then `python -m app.cli quarantine <run_id>`. Fix mapping or ask the merchant to fix the export until quarantine contains only genuinely bad rows.
5. **Tune `guard:`** to the merchant's normal behaviour (pharmacies have lots of out-of-stock; flash-sale merchants have big price swings).
6. **Add a test** with a handful of representative raw rows (see `tests/test_mapping.py`).
7. **First real load** (`--sync full`), check `stats`, then schedule recurring ingests.

Need a transform that doesn't exist? Add a function to `app/mapping/transforms.py`, add it to `TRANSFORMS`, add a unit test.

## On-call: a feed did not apply

| Run status | Meaning | First action |
|---|---|---|
| `BLOCKED` | guard failed, catalog untouched | `report <run_id>`: read `failed_checks`. Truncated/zero-price feeds: contact merchant for a corrected feed. If legitimate (real sale, store closure): `POST /runs/{id}/approve` |
| `FAILED` + "schema drift" | merchant changed their export | compare header with the YAML `column:` names; update mapping or ask merchant |
| `FAILED` + other error | bug or unreadable file | check `error`; the stored copy is in `data/feeds/<run_id>/` for reproduction |
| `SKIPPED` | identical file already applied | nothing to do |
| `COMPLETED` but bad data | guard passed something wrong | `POST /runs/{id}/rollback` (latest run only), then investigate; consider tightening `guard:` |
| HTTP 409 "another run in progress" | concurrent run | wait; a run older than `CATALOG_STALE_RUN_MINUTES` is auto-reaped |

Useful queries: `GET /merchants/{id}/runs`, `GET /runs/{id}/quarantine`, `GET /runs/{id}/changes`.

## Metrics (`/metrics`)

| Metric | Use |
|---|---|
| `catalog_ingestion_runs_total{merchant,status}` | alert on rising `BLOCKED`/`FAILED` per merchant; alert on a merchant with no `COMPLETED` in N hours (stale catalog) |
| `catalog_ingestion_records_total{merchant,outcome}` | trend of `quarantined` vs `valid`: data quality per merchant |
| `catalog_ingestion_duration_seconds{merchant}` | run time regressions |

## Tests and CI

```bash
python -m pytest                                   # SQLite
TEST_DATABASE_URL=postgresql+psycopg://... python -m pytest   # PostgreSQL
```
GitHub Actions runs both on every push (`.github/workflows/ci.yml`).
