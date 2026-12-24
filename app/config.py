"""Configuration loaded from .env."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    gemini_api_key: str = ""
    llm_model: str = "gemini-3.5-flash-lite"

    app_base_url: str = "http://127.0.0.1:8000"
    agency_name: str = "Prime Dhaka Realty"
    default_currency: str = "BDT"
    app_timezone: str = "Asia/Dhaka"

    db_path: str = "data/real_estate_ops.db"
    site_repo_dir: str = "site_repo"

    def resolve_path(self, raw: str) -> Path:
        p = Path(raw)
        return p if p.is_absolute() else PROJECT_ROOT / p

    @property
    def db_file(self) -> Path:
        return self.resolve_path(self.db_path)

    @property
    def site_repo_path(self) -> Path:
        return self.resolve_path(self.site_repo_dir)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
