"""Stage 4: regression guard.

A feed can be *syntactically* perfect and still be a disaster: every price zero, one store
instead of three, half the catalog missing. This stage looks at the planned change set and
refuses to apply anything that looks like a merchant-side accident.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

import pandas as pd

from app.domain import CanonicalRecord
from app.mapping.config import GuardConfig


@dataclass
class Check:
    name: str
    value: float
    threshold: float
    comparator: str  # "<=" or ">="
    passed: bool
    hard: bool = False


@dataclass
class GuardReport:
    checks: list[Check] = field(default_factory=list)
    profile: dict = field(default_factory=dict)

    @property
    def failed(self) -> bool:
        return any(not c.passed for c in self.checks)

    @property
    def hard_failed(self) -> bool:
        return any(not c.passed and c.hard for c in self.checks)

    def to_dict(self) -> dict:
        return {
            "blocked": self.failed,
            "hard_failed": self.hard_failed,
            "failed_checks": [c.name for c in self.checks if not c.passed],
            "checks": [asdict(c) for c in self.checks],
            "profile": self.profile,
        }


def profile_feed(records: list[CanonicalRecord]) -> dict:
    """Summary statistics of the valid, non-delete rows (pandas keeps this short and fast)."""
    active = [r for r in records if not r.is_delete]
    if not active:
        return {"rows": 0, "zero_price_ratio": 0.0, "unavailable_ratio": 0.0,
                "missing_category_ratio": 0.0, "rows_per_store": {}}
    df = pd.DataFrame({
        "store": [r.store_external_id for r in active],
        "price": [r.price_minor for r in active],
        "available": [bool(r.available) for r in active],
        "category": [r.category for r in active],
    })
    return {
        "rows": int(len(df)),
        "zero_price_ratio": round(float((df.price == 0).mean()), 4),
        "unavailable_ratio": round(float((~df.available).mean()), 4),
        "missing_category_ratio": round(float(df.category.isna().mean()), 4),
        "price_p50_minor": int(df.price.median()),
        "price_p95_minor": int(df.price.quantile(0.95)),
        "rows_per_store": {k: int(v) for k, v in df.groupby("store").size().items()},
    }


def evaluate_guard(g: GuardConfig, parse_stats: dict, profile: dict, m: dict, sync_type: str) -> GuardReport:
    rep = GuardReport(profile=profile)

    def add(name: str, value: float, threshold: float, cmp: str, hard: bool = False) -> None:
        ok = value <= threshold if cmp == "<=" else value >= threshold
        rep.checks.append(Check(name, round(float(value), 4), threshold, cmp, ok, hard))

    total, valid = parse_stats["rows_total"], parse_stats["rows_valid"]
    add("min_valid_rows", valid, g.min_valid_rows, ">=", hard=True)
    if total:
        add("quarantine_ratio", parse_stats["rows_quarantined"] / total, g.max_quarantine_ratio, "<=")
    if profile["rows"]:
        add("zero_price_ratio", profile["zero_price_ratio"], g.max_zero_price_ratio, "<=")
        add("unavailable_ratio", profile["unavailable_ratio"], g.max_unavailable_ratio, "<=")
        add("missing_category_ratio", profile["missing_category_ratio"], g.max_missing_category_ratio, "<=")

    prev = m["prev_active_items"]
    if sync_type == "full" and prev > 0:
        add("catalog_size_ratio", m["feed_items"] / prev, g.min_catalog_ratio, ">=")
    if sync_type == "full" and m["prev_store_count"] > 0:
        add("dropped_store_ratio", len(m["dropped_stores"]) / m["prev_store_count"], g.max_dropped_store_ratio, "<=")
    if prev > 0:
        add("delete_ratio", m["planned_item_deletes"] / prev, g.max_delete_ratio, "<=")
    if m["matched_items"] > 0:
        add("extreme_price_change_ratio", m["extreme_price_changes"] / m["matched_items"],
            g.max_extreme_price_change_ratio, "<=")
    return rep
