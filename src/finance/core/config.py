"""Application configuration loaded from the environment.

Secrets never live in the repository. In development they come from a local `.env`
file (git-ignored); in production the server loads them from AWS Parameter Store
(D-071), which is added in milestone 0.3.
"""

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class AppConfig(BaseSettings):
    """Typed configuration. Field names map to upper-case environment variables."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: Literal["dev", "test", "prod"] = "dev"
    # Runtime connection: role app_rw, always subject to row-level security.
    database_url: SecretStr = SecretStr("postgresql://app_rw@localhost:5432/finance")
    # Migrations only: role app_migrate, which owns the tables. Never used by the API or workers.
    migrate_database_url: SecretStr | None = None
    db_connect_timeout_s: float = 3.0
    # Envelope encryption (LLD 3.4). Base64 of 32 random bytes each. Required in prod;
    # in dev and test they are needed only once something encrypts.
    master_kek: SecretStr | None = None
    blind_index_key: SecretStr | None = None
    db_pool_size: int = 5
    # Claude API (D-115). Optional until milestone 1a.2; never logged.
    anthropic_api_key: SecretStr | None = None
    llm_timeout_s: float = 20.0  # LLD 10.1
    llm_max_retries: int = 2
    # healthchecks.io check for the silent-source alarm (D-126, D-140). Optional: without
    # it, source health is still judged, stored and logged, just not pinged out.
    healthchecks_sources_url: SecretStr | None = None
    # Company master (1a.1b, D-141). The SEC requires a contact email on every request;
    # it is the project address, never the owner's. Both optional until a job needs them.
    sec_contact_email: SecretStr | None = None
    openfigi_key: SecretStr | None = None
    # Alpaca market data (news, prices). Only the stream container gets them (D-142).
    alpaca_key: SecretStr | None = None
    alpaca_secret: SecretStr | None = None
    # Finnhub company news and earnings calendar (D-133, D-144). Stream container only.
    finnhub_key: SecretStr | None = None
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_json: bool = True

    @field_validator(
        "healthchecks_sources_url",
        "sec_contact_email",
        "openfigi_key",
        "alpaca_key",
        "alpaca_secret",
        "finnhub_key",
        mode="before",
    )
    @classmethod
    def _empty_is_unset(cls, value: object) -> object:
        # Compose passes an unset optional secret as "" (`${VAR:-}`): treat it as absent.
        return None if value == "" else value


@lru_cache
def get_config() -> AppConfig:
    """Return the process-wide configuration (cached)."""
    return AppConfig()


def sqlalchemy_url(dsn: str) -> str:
    """Turn a libpq-style `postgresql://` URL into one that selects the psycopg 3 driver."""
    for prefix in ("postgresql+psycopg://", "postgresql://", "postgres://"):
        if dsn.startswith(prefix):
            return "postgresql+psycopg://" + dsn.removeprefix(prefix)
    raise ValueError("database URL must start with postgresql://")
