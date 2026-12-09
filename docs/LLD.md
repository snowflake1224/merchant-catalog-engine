# Low-Level Design

All diagrams are [Mermaid](https://mermaid.js.org/) and render natively on GitHub, GitLab, and in VS Code (Markdown Preview Mermaid Support extension).

## 1. Module map

| Module | Responsibility | Pure? |
|---|---|---|
| `app/domain.py` | `CanonicalRecord` (pydantic), GTIN check, `stable_hash`, product/item field extraction | yes |
| `app/mapping/transforms.py` | Named field transforms registry | yes |
| `app/mapping/config.py` | YAML schema (`MappingConfig`, `FieldSpec`, `GuardConfig`), validation at load time | yes |
| `app/mapping/mapper.py` | raw row → `CanonicalRecord` + per-field errors | yes |
| `app/ingestion/readers.py` | CSV/JSON row iterators, schema-drift check, checksum | I/O |
| `app/ingestion/parser.py` | read → map → validate → dedupe → quarantine list | yes (given file) |
| `app/ingestion/planner.py` | diff against DB state → `Plan` (**read-only**) | reads DB |
| `app/ingestion/guard.py` | `profile_feed` (pandas) + `evaluate_guard` → `GuardReport` | yes |
| `app/ingestion/applier.py` | execute plan + write change log | writes DB |
| `app/ingestion/rollback.py` | replay change log in reverse | writes DB |
| `app/ingestion/pipeline.py` | orchestration, locking, idempotency, status, metrics | orchestrator |
| `app/main.py` / `app/cli.py` | HTTP and command-line adapters | adapters |

Dependency direction: adapters → pipeline → (parser, planner, guard, applier) → (mapping, domain, models). Nothing in `mapping/` or `domain.py` imports the database, which is why most logic is unit-testable without one.

## 2. Class diagram

```mermaid
classDiagram
    class MappingConfig {
        +str merchant_id
        +str format
        +str currency
        +str price_unit
        +FieldSpec product_id
        +FieldSpec store_id
        +dict fields
        +dict attributes
        +FieldSpec delete_flag
        +GuardConfig guard
        +required_columns() list
    }
    class FieldSpec {
        +str column
        +list transforms
        +dict value_map
        +bool optional
    }
    class GuardConfig {
        +float max_quarantine_ratio
        +float min_catalog_ratio
        +float max_delete_ratio
        +float max_zero_price_ratio
        +float extreme_price_factor
    }
    class CanonicalRecord {
        +str store_external_id
        +str product_external_id
        +str name
        +str barcode
        +int price_minor
        +str currency
        +bool available
        +dict attributes
        +bool is_delete
    }
    class ParseResult {
        +list records
        +list quarantine
        +dict stats
    }
    class Plan {
        +list product_ops
        +list item_ops
        +dict counters
        +dict metrics
        +dict warnings
    }
    class ProductOp {
        +str kind
        +str external_id
        +dict fields
        +Product product
    }
    class ItemOp {
        +str kind
        +str store_ext
        +str product_ext
        +Item item
    }
    class GuardReport {
        +list checks
        +dict profile
        +failed() bool
        +hard_failed() bool
    }
    class IngestionRun {
        +str id
        +str status
        +str feed_checksum
        +dict counters
        +dict regression_report
    }

    MappingConfig "1" *-- "many" FieldSpec
    MappingConfig "1" *-- "1" GuardConfig
    MappingConfig ..> CanonicalRecord : mapper produces
    ParseResult "1" o-- "many" CanonicalRecord
    Plan "1" o-- "many" ProductOp
    Plan "1" o-- "many" ItemOp
    ParseResult ..> Plan : planner consumes
    Plan ..> GuardReport : guard evaluates
    GuardReport ..> IngestionRun : recorded on
```

## 3. Entity-relationship diagram

```mermaid
erDiagram
    MERCHANT ||--o{ STORE : has
    MERCHANT ||--o{ PRODUCT : sells
    MERCHANT ||--o{ INGESTION_RUN : receives
    STORE ||--o{ ITEM : lists
    PRODUCT ||--o{ ITEM : offered_as
    INGESTION_RUN ||--o{ QUARANTINE_RECORD : rejects
    INGESTION_RUN ||--o{ CHANGE_LOG : records

    MERCHANT {
        string id PK
        string name
    }
    STORE {
        int id PK
        string merchant_id FK
        string external_id "UNIQUE with merchant_id"
    }
    PRODUCT {
        string id PK "stable UUID"
        string merchant_id FK
        string external_id "UNIQUE with merchant_id, may churn"
        string barcode "indexed with merchant_id"
        string name
        string brand
        string size
        string category
        json attributes
        string content_hash
        string status "ACTIVE or DELETED"
    }
    ITEM {
        int id PK
        int store_id FK
        string product_id FK "UNIQUE with store_id"
        int price_minor "integer minor units"
        string currency
        bool available
        string content_hash
        string status "ACTIVE or DELETED"
    }
    INGESTION_RUN {
        string id PK
        string merchant_id FK
        string sync_type "full or incremental"
        string status
        string feed_checksum
        json counters
        json regression_report
    }
    QUARANTINE_RECORD {
        int id PK
        string run_id FK
        int row_number
        json raw
        json errors
    }
    CHANGE_LOG {
        int id PK
        string run_id FK
        string entity_type "product or item"
        string entity_id
        string change_type "CREATE UPDATE DELETE RESTORE ID_REMAP"
        json before
        json after
    }
```

Soft deletes (`status = DELETED`) are used for products and items so a delete is reversible and a re-appearing product is `RESTORE`d instead of duplicated.

## 4. Sequence: one ingestion run

```mermaid
sequenceDiagram
    autonumber
    participant C as Client (API or CLI)
    participant PL as pipeline.run_ingestion
    participant DB as Database
    participant PA as parser
    participant PN as planner
    participant G as guard
    participant AP as applier

    C->>PL: merchant, file, sync_type, dry_run, force
    PL->>PL: sha256 of file
    PL->>DB: reap stale RUNNING rows
    PL->>DB: INSERT run(status=RUNNING)
    alt another RUNNING run exists
        DB-->>PL: unique index violation
        PL-->>C: ConcurrentRunError (HTTP 409)
    end
    PL->>PL: copy feed to data/feeds/run_id/
    PL->>DB: pg_advisory_xact_lock (PostgreSQL only)
    PL->>DB: latest COMPLETED run for merchant
    alt same checksum and sync type
        PL->>DB: status=SKIPPED
        PL-->>C: SKIPPED
    end
    PL->>PA: parse_feed(path, mapping)
    PA-->>PL: records, quarantine, stats (or FeedError)
    PL->>PN: build_plan(session, records, sync_type)
    PN->>DB: SELECT products, stores, items (read only)
    PN-->>PL: Plan (ops, counters, metrics)
    PL->>G: profile_feed + evaluate_guard
    G-->>PL: GuardReport
    PL->>DB: save counters, report, quarantine rows
    alt dry_run
        PL->>DB: status=DRY_RUN
    else hard failure, or soft failure without force
        PL->>DB: status=BLOCKED (catalog untouched)
    else
        PL->>AP: apply_plan
        AP->>DB: upsert products and items, flush
        AP->>DB: INSERT change_log (before and after)
        PL->>DB: status=COMPLETED, COMMIT
    end
    PL-->>C: run summary (HTTP 200, 409 or 422)
```

## 5. Run status state machine

```mermaid
stateDiagram-v2
    [*] --> RUNNING: admitted
    RUNNING --> SKIPPED: identical feed already applied
    RUNNING --> DRY_RUN: dry_run requested
    RUNNING --> BLOCKED: guard failed
    RUNNING --> FAILED: unusable feed or crash
    RUNNING --> COMPLETED: applied
    BLOCKED --> OVERRIDDEN: operator approve (new forced run COMPLETED)
    COMPLETED --> ROLLED_BACK: operator rollback (latest only)
    SKIPPED --> [*]
    DRY_RUN --> [*]
    FAILED --> [*]
    OVERRIDDEN --> [*]
    ROLLED_BACK --> [*]
    COMPLETED --> [*]
    BLOCKED --> [*]
```

## 6. Regression guard

```mermaid
flowchart TD
    S["Plan + parse stats + feed profile"] --> H{"valid rows >= 1 ?<br/>HARD check"}
    H -- no --> HB["BLOCKED, hard<br/>force cannot override"]
    H -- yes --> Q["Evaluate soft checks"]
    Q --> A{"any soft check failed?"}
    A -- no --> OK["Apply plan"]
    A -- yes --> F{"force = true ?"}
    F -- yes --> OK
    F -- no --> SB["BLOCKED, soft<br/>operator can approve"]
```

| Check | Value | Default threshold | Applies to |
|---|---|---|---|
| `min_valid_rows` (**hard**) | valid unique rows | `>= 1` | always |
| `quarantine_ratio` | quarantined / total rows | `<= 0.10` | always |
| `zero_price_ratio` | price == 0 / active rows | `<= 0.02` | always |
| `unavailable_ratio` | not available / active rows | `<= 0.80` | always |
| `missing_category_ratio` | no category / active rows | `<= 0.50` | always |
| `catalog_size_ratio` | feed items / previously active items | `>= 0.60` | full sync, has baseline |
| `dropped_store_ratio` | stores that vanished / previously active stores | `<= 0.25` | full sync, has baseline |
| `delete_ratio` | planned item deletes / previously active items | `<= 0.20` | has baseline |
| `extreme_price_change_ratio` | price moves beyond x5 or below /5, / matched items | `<= 0.05` | has baseline |

*Has baseline* means the merchant already has active items: the very first load has nothing to compare against, so relative checks are skipped. Thresholds live in each merchant's YAML (`guard:`), because a pharmacy and a supermarket have different normal behaviour.

## 7. Planner algorithm

Inputs: validated `records`, current DB state for the merchant, `sync_type`. Output: a `Plan`. **No writes.**

```text
existing_products = {external_id -> Product}        existing_items = {(store_pk, product_pk) -> Item}
active  = records where not is_delete               deletes = records where is_delete

# Products ------------------------------------------------------------
feed_products = first occurrence of each product_external_id  (product-level fields + hash)
for each (ext, fields, hash) in feed_products:
    if ext in existing_products:
        DELETED          -> RESTORE
        hash differs     -> UPDATE
        else             -> unchanged
    else:
        candidates = ACTIVE existing products with the same barcode
                     whose external_id is NOT in the feed and not already claimed
        if exactly one candidate -> REMAP   (keep UUID, change external_id)   # ID churn
        else                     -> CREATE
if full sync:  ACTIVE products absent from the feed and not remapped -> DELETE

# Items ---------------------------------------------------------------
for each record in active:
    item = existing_items[(store, resolved_product)]
    none                 -> CREATE
    DELETED              -> RESTORE
    hash differs         -> UPDATE   (track price change; flag if beyond x5 or /5)
    else                 -> unchanged
if full sync:   ACTIVE existing items not matched by the feed -> DELETE
if incremental: only items named by a record with is_delete=true -> DELETE   # never delete by omission
```

Warnings (reported, not blocking): `product_attribute_conflicts` (stores disagree about a product; first wins) and `barcode_collisions` (two merchant IDs share a barcode in one feed).

## 8. Applier and change log

`apply_plan` runs in the caller's transaction:

1. Execute product ops, then item ops. Before mutating an existing row it snapshots the mutable columns (`PRODUCT_SNAP` / `ITEM_SNAP`).
2. `session.flush()` so new rows have primary keys.
3. Write one `ChangeLog` row per touched entity with `before` (null for CREATE) and `after`.

**Rollback** (`rollback_run`) preconditions: status is `COMPLETED` and it is the merchant's **latest** COMPLETED run (older runs may depend on its state). It replays the change log in reverse: `CREATE` → delete the row; everything else → write `before` back. Because items are logged after products, reverse order removes items before their products. Limitation: stores created by the run remain (empty).

## 9. Concurrency and idempotency

| Mechanism | What it guarantees |
|---|---|
| Partial unique index `uq_one_running_run_per_merchant` (`WHERE status='RUNNING'`) | At most one in-flight run per merchant, enforced by the DB, not by application hope. Works on SQLite and PostgreSQL. |
| Stale-run reaper (`CATALOG_STALE_RUN_MINUTES`) | A crashed worker cannot block a merchant forever. |
| `pg_advisory_xact_lock(hash(merchant))` | Serialises writers across processes on PostgreSQL for the plan + apply window; released at commit/rollback. |
| Feed checksum vs latest COMPLETED run | Re-delivered files are no-ops (`SKIPPED`). |
| Content hash diff | Even a *different* file with the same content produces zero changes. |
| Single transaction for apply | A crash mid-apply leaves the previous catalog intact. |

## 10. Mapping DSL reference

```yaml
merchant_id: freshmart              # primary key everywhere
format: csv | json
currency: INR
price_unit: major | minor           # major = rupees (x100), minor = paise
csv: {delimiter: ",", encoding: utf-8-sig}
json_records_path: products         # dotted path to the array (json only)
store_id: {column: store_code}      # or: default_store_id: MY-ONLINE-STORE
product_id: {column: sku}
fields:                              # name, price, available are mandatory
  name:      {column: product_name, transforms: [collapse_ws, smart_title]}
  category:  {column: dept, value_map: {bev: Beverages}, transforms: [...]}
  price:     {column: mrp, transforms: [parse_price]}
  available: {column: stock_qty, transforms: [qty_to_bool]}
attributes:                          # free-form extras kept on the product
  prescription_required: {column: rx_required, transforms: [to_bool], optional: true}
delete_flag: {column: discontinued, transforms: [to_bool], optional: true}
guard: {max_delete_ratio: 0.2}
```

Evaluation order for each field: read `column` (CSV header, or dotted JSON path like `pricing.amount_paise`) → blank becomes null → `default` if null → `value_map` (case-insensitive) → `transforms` left to right. Any transform error becomes a per-field quarantine error rather than a crash. Columns not marked `optional: true` must exist in the CSV header, otherwise the run `FAILED` with *schema drift*.

| Transform | Example |
|---|---|
| `strip`, `lower`, `upper`, `collapse_ws` | whitespace / case clean-up |
| `smart_title` | `AURORA COLA` → `Aurora Cola`; leaves `iPhone` alone |
| `digits_only` | `890 1234-5678` → `89012345678` |
| `parse_price` | `₹ 1,299.50`, `Rs. 40` → `Decimal` |
| `parse_price_eu` | `1.299,50` → `1299.50` |
| `to_bool` | `Y`, `IN_STOCK`, `ja` → true; `0`, `OUT_OF_STOCK`, `nein` → false |
| `qty_to_bool` | `12` → true, `0` → false |
| `normalize_size` | `500ML`, `500 Ml` → `500 ml` |

## 11. API reference

| Method + path | Purpose | Notes |
|---|---|---|
| `POST /merchants/{id}/ingest` | upload + run | multipart `file`; query `sync_type`, `dry_run`, `force` |
| `GET /merchants` | configured merchants | |
| `GET /merchants/{id}/runs` | run history | newest first |
| `GET /merchants/{id}/stats` | active stores/products/items + last run | |
| `GET /merchants/{id}/products` | browse | `status`, `barcode`, `limit`, `offset` |
| `GET /products/{uuid}` | product + all store items | |
| `GET /runs/{id}` | one run with counters + guard report | |
| `GET /runs/{id}/quarantine` | rejected rows + reasons | |
| `GET /runs/{id}/changes` | before/after audit trail | |
| `POST /runs/{id}/approve` | override a soft-BLOCKED run | hard failures refuse |
| `POST /runs/{id}/rollback` | undo latest COMPLETED run | |
| `GET /health`, `GET /metrics` | liveness, Prometheus | |

## 12. Error handling matrix

| Condition | Exception / status | HTTP | Persisted? |
|---|---|---|---|
| Unknown merchant | `HTTPException` | 404 | no |
| Another run in progress | `ConcurrentRunError` | 409 | no |
| Schema drift, unreadable file, wrong JSON shape | `FeedError` → run `FAILED` | 422 | yes |
| Guard failure | run `BLOCKED` | 409 | yes (counters + report) |
| Unexpected exception | run `FAILED` with `Type: message`, transaction rolled back | 422 | yes |
| Rollback precondition not met | `RollbackError` | 409 | no |
