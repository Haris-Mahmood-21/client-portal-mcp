"""Application configuration loaded from environment and .env."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for database, confirmation TTL, audit caps, and HTTP server.

    Note: PORTAL_API_TOKEN is intentionally excluded so Streamable HTTP mode cannot
    accidentally fall back to the stdio environment token.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = "postgresql+psycopg://portal:portal@localhost:5432/client_portal"
    test_database_url: str = (
        "postgresql+psycopg://portal:portal@localhost:5432/client_portal_test"
    )
    confirmation_ttl_seconds: int = Field(default=300, ge=30, le=3600)
    audit_max_text_chars: int = Field(default=4096, ge=256, le=65536)
    portal_host: str = "127.0.0.1"
    portal_port: int = Field(default=8000, ge=1, le=65535)


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
