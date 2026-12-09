# Design Decisions and Trade-offs

Each entry: the decision, why, what it costs.

## 1. Declarative YAML mappings + shared transforms, not per-merchant code
**Why:** onboarding becomes a config change that can be reviewed and versioned in git; transforms are unit-tested once. Mappings are validated at load (unknown transform, missing mandatory field) so a typo fails at startup, not at 3am.
**Cost:** logic that doesn't fit the DSL needs a new transform. That is intended: it forces the logic to be shared and tested.

## 2. Plan first, apply second
**Why:** a read-only `Plan` makes dry-run, reconciliation and the guard free, and lets the guard report what a blocked run *would* have done ("would delete 556 items").
**Cost:** the plan holds the full diff in memory (see scaling path).

## 3. Block by default; hard vs soft failures
**Why:** a wrongly rejected feed costs hours of staleness; a wrongly accepted one can wipe a catalog. Asymmetric risk, so the default is block, with an explicit operator `approve`. An empty feed is a *hard* failure that `force` cannot override.
**Cost:** thresholds need per-merchant tuning, hence `guard:` in each YAML.

## 4. Quarantine, never silently drop
**Why:** the merchant's data team needs row numbers and per-field reasons to fix their export. Quarantine ratio is itself a guard check, so "most of the feed is garbage" blocks.

## 5. Stable internal UUID, external ID treated as mutable
**Why:** merchants re-key their catalogs. Treating `external_id` as identity would delete and recreate the whole catalog and lose history. Matching a *single* unclaimed barcode candidate remaps the ID instead.
**Cost / risk:** a wrong barcode in the merchant's data could remap the wrong product. Mitigations: only unique matches, only ACTIVE products absent from the feed, GTIN checksum validation, and the change log (`ID_REMAP`) makes it reversible.

## 6. Money as integer minor units
Floats cannot represent most decimal prices exactly. Parsing goes through `Decimal`, rounded half-up once, and is stored as an integer.

## 7. Soft deletes + change log with before/after
**Why:** reversibility and audit. A re-appearing product is `RESTORE`d. Rollback is a replay of the change log rather than a database backup restore.
**Cost:** change-log growth; needs a retention policy in production.

## 8. Idempotency in two layers
Checksum skip is cheap and obvious; the content-hash diff is the real guarantee, since a re-exported file with different formatting still produces zero changes (tested: 500 of 600 rows unchanged after a full re-render with different casing, whitespace and price formats).

## 9. Concurrency enforced by the database
A partial unique index (`WHERE status='RUNNING'`) beats an application-level "check then insert". Crashed workers are handled by a stale-run reaper. PostgreSQL additionally takes an advisory lock.

## 10. SQLite *and* PostgreSQL, same suite
SQLite makes the project runnable in 30 seconds. Running the 72 tests on real PostgreSQL in CI caught a class of bug SQLite hides (foreign-key enforcement); SQLite now has `PRAGMA foreign_keys=ON` to match.

## Mapping to the public marketplace catalog concepts
| Concept in this project | Real-world analogue |
|---|---|
| YAML mapping + transforms | Partner "mappers" translating feeds into the internal model |
| Catalog / Product / Item | Catalog, product (what is sold), item (how it is offered per store) |
| Barcode-based remap, UUID kept | Handling external-ID churn between syncs |
| Full vs incremental | Full reconciliation vs delta feeds |
| Regression guard | Regression detection before publishing a catalog |
| Run history + quarantine + metrics | Integration-quality ownership and on-call visibility |

## Honest limitations
1. **Throughput.** Row-by-row ORM apply. Measured on one dev machine with 50k rows: about 3,000 rows/s initial load on PostgreSQL, 10-16k rows/s for re-syncs where most rows are unchanged. Run `make bench` for your own numbers.
2. **Synchronous.** No queue; a huge feed holds an HTTP request open.
3. **Whole feed in memory.** Fine for hundreds of thousands of rows, not tens of millions.
4. **No auth, no Alembic migrations, no SFTP poller.**
5. **Rollback** is latest-run-only, and stores created by a rolled-back run remain as empty rows.
6. **Currency exponent** is assumed to be 2 for `price_unit: major`.
7. **Product-level fields** come from the first row seen; disagreement across stores is reported as a warning, not resolved.
8. Docker files were written but not executed in the build environment; the app itself was verified on SQLite and PostgreSQL 16.
