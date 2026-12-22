"""Alembic environment. Migrations are hand-written SQL (expand/contract, LLD 1)."""

from alembic import context
from sqlalchemy import create_engine, text

from finance.core.config import get_config, sqlalchemy_url
from finance.core.errors import ConfigError

VERSION_SCHEMA = "ops"


def _url() -> str:
    url = get_config().migrate_database_url
    if url is None:
        raise ConfigError("MIGRATE_DATABASE_URL is not set (role app_migrate)")
    return sqlalchemy_url(url.get_secret_value())


def run_migrations_online() -> None:
    engine = create_engine(_url())
    with engine.connect() as connection:
        # The version table lives in `ops`, so the schema must exist before Alembic starts.
        connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {VERSION_SCHEMA}"))
        connection.commit()
        context.configure(
            connection=connection,
            target_metadata=None,
            version_table_schema=VERSION_SCHEMA,
            transaction_per_migration=True,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    raise SystemExit("offline mode is not supported; run against a database")
run_migrations_online()
