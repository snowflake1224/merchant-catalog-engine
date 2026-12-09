"""Throughput benchmark on a synthetic FreshMart-format feed.

    python scripts/benchmark.py --rows 50000
    CATALOG_DATABASE_URL=postgresql+psycopg://... python scripts/benchmark.py --rows 100000

Reports wall-clock time for: initial load, no-op re-sync (one row changed), and a 5% price-change sync.
Numbers depend entirely on your machine and database; measure, then quote what you measured.
"""
from __future__ import annotations

import argparse
import csv
import random
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from generate_sample_feeds import FM_HEADER, ean13  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.db import drop_db, init_db, make_engine, make_session_factory  # noqa: E402
from app.ingestion.pipeline import run_ingestion  # noqa: E402
from app.mapping.config import load_mappings  # noqa: E402


def build(rows: int, stores: int, rng: random.Random):
    per_store = rows // stores
    data = []
    for s in range(stores):
        for i in range(per_store):
            data.append([f"STORE-{s:03d}", f"SKU-{i:07d}", f"Brand{i % 50} Product {i}", f"Brand{i % 50}",
                         ean13("890" + f"{i:09d}"), "500 ml", "Beverages", f"{rng.randint(1000, 90000) / 100:.2f}",
                         str(rng.choice([0, 5, 20])), "", ""])
    return data


def write(path: Path, data):
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(FM_HEADER)
        w.writerows(data)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", type=int, default=50_000)
    ap.add_argument("--stores", type=int, default=5)
    ap.add_argument("--reset", action="store_true", help="drop all tables first (default: yes for sqlite temp db)")
    args = ap.parse_args()

    settings = get_settings()
    url = settings.database_url
    tmp = Path(tempfile.mkdtemp())
    if url.startswith("sqlite"):
        url = f"sqlite:///{tmp / 'bench.db'}"
    engine = make_engine(url)
    if args.reset or url.startswith("sqlite"):
        drop_db(engine)
    init_db(engine)
    Session = make_session_factory(engine)
    cfg = load_mappings(settings.mappings_dir)["freshmart"]
    cfg.merchant_id = "bench"  # isolated merchant id so benchmarking never touches real data

    rng = random.Random(1)
    data = build(args.rows, args.stores, rng)
    feeds = tmp / "feeds"

    def timed(label, rows):
        f = tmp / f"{label}.csv"
        write(f, rows)
        with Session() as db:
            t = time.perf_counter()
            run = run_ingestion(db, cfg, f, "full", feed_store_dir=str(feeds))
            dt = time.perf_counter() - t
        c = run.counters
        print(f"{label:<22} {run.status:<10} {dt:7.2f}s  {len(rows) / dt:9,.0f} rows/s  "
              f"created={c.get('items_created', 0)} updated={c.get('items_updated', 0)} unchanged={c.get('items_unchanged', 0)}")

    print(f"db={url.split('@')[-1] if '@' in url else 'sqlite'}  rows={len(data):,}  stores={args.stores}")
    timed("initial_load", data)
    one = [r[:] for r in data]; one[0][7] = "1.23"
    timed("resync_1_row_changed", one)
    five = [r[:] for r in data]
    for r in rng.sample(five, len(five) // 20):
        r[7] = f"{float(r[7]) * 1.1:.2f}"
    timed("resync_5pct_price_chg", five)
    shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
