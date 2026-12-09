"""Prometheus metrics exposed at /metrics."""
from prometheus_client import Counter, Histogram

RUNS = Counter("catalog_ingestion_runs_total", "Ingestion runs by outcome", ["merchant", "status"])
RECORDS = Counter("catalog_ingestion_records_total", "Feed rows by outcome", ["merchant", "outcome"])
DURATION = Histogram("catalog_ingestion_duration_seconds", "Ingestion run duration", ["merchant"])
