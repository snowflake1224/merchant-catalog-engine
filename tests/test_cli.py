import os

import pytest

from app import cli
from app.config import get_settings
from tests.conftest import ROOT, SAMPLE


@pytest.fixture()
def cli_env(tmp_path, monkeypatch):
    monkeypatch.chdir(ROOT)
    monkeypatch.setenv("CATALOG_DATABASE_URL", f"sqlite:///{tmp_path / 'cli.db'}")
    monkeypatch.setenv("CATALOG_FEED_STORE_DIR", str(tmp_path / "feeds"))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_ingest_runs_report_and_rollback(cli_env, capsys):
    assert cli.main(["ingest", "mercato", str(SAMPLE / "mercato_full_v1.csv")]) == 0
    out = capsys.readouterr().out.splitlines()
    run_id = out[0]
    assert "COMPLETED" in out[1]
    assert cli.main(["runs", "--merchant", "mercato"]) == 0
    assert cli.main(["report", run_id]) == 0
    assert cli.main(["rollback", run_id]) == 0
    assert cli.main(["ingest", "nobody", "x"]) == 2


def test_blocked_feed_gives_nonzero_exit(cli_env):
    cli.main(["ingest", "freshmart", str(SAMPLE / "freshmart_full_v1.csv")])
    assert cli.main(["ingest", "freshmart", str(SAMPLE / "freshmart_bad_truncated.csv")]) == 1


def test_demo_runs_end_to_end(cli_env, capsys):
    assert cli.main(["demo", "--reset"]) == 0
    out = capsys.readouterr().out
    assert "BLOCKED" in out and "UUIDs preserved for" in out and "ROLLED_BACK" in out
