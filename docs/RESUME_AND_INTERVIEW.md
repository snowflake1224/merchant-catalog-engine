# Resume and Interview Notes

## Resume bullets (edit; only claim what you can explain)

**Merchant Catalog Integration Engine** | Python, FastAPI, PostgreSQL, pandas, pytest, Docker, GitHub Actions

- Built a partner-feed integration service that maps heterogeneous merchant catalogs (CSV, nested JSON, Latin-1 semicolon CSV with European decimals) into one canonical Catalog/Product/Item model using declarative YAML mappings and a tested transform library.
- Designed a **regression guard** (9 checks, soft/hard failures) that blocks catastrophic feeds (all-zero prices, truncated catalogs, dropped stores) before they reach the live catalog; added dry-run reconciliation, operator approval, and change-log-based rollback.
- Implemented idempotent ingestion (feed checksum + content-hash diff), barcode-based recovery from external-ID churn preserving internal UUIDs, and database-enforced one-run-per-merchant concurrency.
- Wrote 72 tests, run on both SQLite and PostgreSQL in CI; exposed run history, quarantine and Prometheus metrics for on-call debugging.

Add a measured performance line only after running `make bench` yourself on your machine and quoting what you saw (rows/s, row count, database).

## 60-second pitch
"Merchants send catalogs in different formats and quality, and one bad feed can break a marketplace catalog. I built an integration engine where each merchant is a YAML mapping into a canonical model. Rows that fail validation are quarantined with reasons, the feed is diffed against current state, and a regression guard blocks feeds that look like accidents, like all prices zero or a store disappearing. Everything is audited and reversible, and it's idempotent so retries are safe."

## Map to the job description
| JD line | Evidence |
|---|---|
| Build high-quality integrations on the inventory/catalog platform | three merchants, three formats, one model |
| Accountable for ongoing integration quality, on-call | run history, quarantine API, metrics, runbook (`OPERATIONS.md`) |
| Respond to maintenance requests for live integrations | mappings are config; dry-run to reproduce; stored feed copies |
| Identify gaps in the catalog model | `barcode_collisions` and `product_attribute_conflicts` warnings; attributes JSON for fields the model lacks |
| Python, attention to detail, process discipline | GTIN checksum, integer money, 72 tests, CI |
| Communication with partner teams | per-row, per-field quarantine reasons you can send to a merchant |

## Questions to be ready for
1. **Why quarantine instead of failing the whole feed?** Isolate blame; keep good data flowing; quarantine ratio is itself guarded.
2. **How do you handle a merchant changing IDs?** Barcode match to a single unclaimed ACTIVE product, keep UUID, log `ID_REMAP`, reversible. Know the risk (bad barcodes).
3. **What if the guard blocks a legitimate big sale?** Soft failure: operator `approve`. Empty feed is hard.
4. **Full vs incremental?** Full reconciles and may delete by absence (guarded); incremental never deletes by omission, only by explicit flag.
5. **How is it idempotent?** Checksum skip + content-hash diff + unique constraints.
6. **How does rollback work and what are its limits?** Replay the change log in reverse; latest run only; stores remain.
7. **What breaks at 100x?** ORM row loop and in-memory plan. Answer: queue, chunked streaming, COPY to staging + set-based upsert (see `HLD.md` section 8).
8. **What did running on PostgreSQL teach you?** SQLite hides FK violations; the partial unique index and advisory lock need a real DB.
9. **How would you add SFTP pull?** A poller per merchant that downloads to the same intake function; the pipeline doesn't change.
