"""Feed readers: CSV / JSON files -> stream of (row_number, raw_dict, malformed_reason)."""
from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
from typing import Iterator

from app.mapping.config import MappingConfig


class FeedError(Exception):
    """The feed as a whole is unusable (unreadable, schema drift, wrong shape)."""


def file_checksum(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _iter_csv(path: Path, cfg: MappingConfig) -> Iterator[tuple[int, dict | None, str | None]]:
    try:
        with open(path, newline="", encoding=cfg.csv.encoding) as fh:
            reader = csv.reader(fh, delimiter=cfg.csv.delimiter)
            try:
                header = [h.strip() for h in next(reader)]
            except StopIteration:
                raise FeedError("feed is empty (no header row)") from None
            missing = [c for c in cfg.required_columns() if c not in header]
            if missing:
                raise FeedError(f"schema drift: required columns missing from feed header: {missing}")
            for row in reader:
                if not any(cell.strip() for cell in row):
                    continue
                if len(row) != len(header):
                    yield reader.line_num, {"_raw": row}, (
                        f"malformed_row: expected {len(header)} columns, got {len(row)}")
                    continue
                yield reader.line_num, dict(zip(header, row)), None
    except UnicodeDecodeError as exc:
        raise FeedError(f"cannot decode feed as {cfg.csv.encoding}: {exc}") from exc
    except csv.Error as exc:
        raise FeedError(f"csv parse error: {exc}") from exc


def _iter_json(path: Path, cfg: MappingConfig) -> Iterator[tuple[int, dict | None, str | None]]:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise FeedError(f"invalid JSON: {exc}") from exc
    if cfg.json_records_path:
        for part in cfg.json_records_path.split("."):
            if not isinstance(data, dict) or part not in data:
                raise FeedError(f"schema drift: records path {cfg.json_records_path!r} not found")
            data = data[part]
    if not isinstance(data, list):
        raise FeedError("expected a JSON array of records")
    for i, rec in enumerate(data, start=1):
        if isinstance(rec, dict):
            yield i, rec, None
        else:
            yield i, {"_raw": rec}, "malformed_row: record is not an object"


def iter_rows(path: str | Path, cfg: MappingConfig) -> Iterator[tuple[int, dict | None, str | None]]:
    p = Path(path)
    if not p.exists():
        raise FeedError(f"feed not found: {p}")
    return _iter_csv(p, cfg) if cfg.format == "csv" else _iter_json(p, cfg)
