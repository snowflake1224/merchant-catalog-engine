"""Runtime settings, overridable with CATALOG_* environment variables."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CATALOG_", env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./catalog.db"
    mappings_dir: str = "merchants"
    feed_store_dir: str = "data/feeds"
    max_quarantine_rows_persisted: int = 10_000
    stale_run_minutes: int = 30


@lru_cache
def get_settings() -> Settings:
    return Settings()
