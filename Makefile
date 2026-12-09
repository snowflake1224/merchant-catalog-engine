.PHONY: install sample test test-pg demo run bench up down clean

install:            ## create venv and install dependencies
	python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements-dev.txt

sample:             ## (re)generate deterministic sample feeds
	python scripts/generate_sample_feeds.py > /dev/null

test:               ## run the test suite on SQLite
	python -m pytest

test-pg:            ## run the test suite on PostgreSQL (needs TEST_DATABASE_URL)
	@test -n "$$TEST_DATABASE_URL" || (echo "set TEST_DATABASE_URL=postgresql+psycopg://user:pass@host/db" && exit 1)
	python -m pytest

demo:               ## scripted end-to-end scenario (drops and recreates tables!)
	python -m app.cli demo --reset

run:                ## API on http://localhost:8000/docs
	uvicorn app.main:create_app --factory --reload

bench:              ## throughput benchmark, 50k rows
	python scripts/benchmark.py --rows 50000

up:                 ## API + PostgreSQL via Docker
	docker compose up --build

down:
	docker compose down -v

clean:
	rm -rf catalog.db data/feeds .pytest_cache .coverage
