"""Application configuration loaded from the environment.

Secrets never live in the repository. In development they come from a local `.env`
file (git-ignored); in production the server loads them from AWS Parameter Store
(D-071), which is added in milestone 0.2/0.3.
"""

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class AppConfig(BaseSettings):
    """Typed configuration. Field names map to upper-case environment variables."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: Literal["dev", "test", "prod"] = "dev"
    database_url: SecretStr = SecretStr("postgresql://finance@localhost:5432/finance")
    db_connect_timeout_s: float = 3.0


@lru_cache
def get_config() -> AppConfig:
    """Return the process-wide configuration (cached)."""
    return AppConfig()
