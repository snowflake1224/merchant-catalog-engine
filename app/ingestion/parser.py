"""Stage 1-2: read, map, validate, de-duplicate. Bad rows are quarantined, never dropped silently."""
from __future__ import annotations

from dataclasses import dataclass, field

from app.domain import CanonicalRecord, stable_hash
from app.ingestion.readers import iter_rows
from app.mapping.config import MappingConfig
from app.mapping.mapper import map_row


@dataclass
class QuarantineEntry:
    row_number: int
    raw: dict
    errors: list[dict]


@dataclass
class ParseResult:
    records: list[CanonicalRecord] = field(default_factory=list)
    quarantine: list[QuarantineEntry] = field(default_factory=list)
    stats: dict = field(default_factory=dict)


def parse_feed(path: str, cfg: MappingConfig) -> ParseResult:
    res = ParseResult()
    seen: dict[tuple[str, str], str] = {}
    total = dup_dropped = 0

    for row_no, raw, malformed in iter_rows(path, cfg):
        total += 1
        if malformed:
            res.quarantine.append(QuarantineEntry(
                row_no, raw or {}, [{"field": "row", "code": "malformed_row", "message": malformed}]))
            continue
        mapped = map_row(row_no, raw, cfg)
        if mapped.errors or mapped.record is None:
            res.quarantine.append(QuarantineEntry(row_no, raw, mapped.errors))
            continue
        rec = mapped.record
        key = (rec.store_external_id, rec.product_external_id)
        digest = stable_hash(rec.model_dump())
        if key in seen:
            if seen[key] == digest:
                dup_dropped += 1  # exact duplicate: harmless, count and drop
            else:
                res.quarantine.append(QuarantineEntry(row_no, raw, [{
                    "field": "record", "code": "duplicate_key_conflict",
                    "message": f"store/product {key} appears earlier in the feed with different values"}]))
            continue
        seen[key] = digest
        res.records.append(rec)

    res.stats = {
        "rows_total": total,
        "rows_valid": len(res.records),
        "rows_quarantined": len(res.quarantine),
        "duplicates_dropped": dup_dropped,
    }
    return res
