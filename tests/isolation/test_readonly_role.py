"""The owner's read-only role, app_ro (D-146), against real Postgres and real grants."""

import os
import secrets
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from finance.core.config import sqlalchemy_url
from tests.isolation.conftest import create_user

pytestmark = pytest.mark.integration

SQL = (Path(__file__).parents[2] / "deploy" / "postgres" / "03-readonly.sql").read_text()


async def _setup(admin_db: AsyncEngine, password: str | None) -> None:
    # What deploy.sh sends: the password as a session setting, then the file.
    async with admin_db.begin() as conn:
        if password is not None:
            await conn.execute(text(f"SET finance.ro_password TO '{password}'"))
        await conn.execute(text(SQL))


@pytest.fixture
async def ro(admin_db: AsyncEngine) -> AsyncIterator[AsyncEngine]:
    password = secrets.token_urlsafe(24)
    await _setup(admin_db, password)
    url = make_url(sqlalchemy_url(os.environ["ADMIN_DATABASE_URL"]))
    engine = create_async_engine(url.set(username="app_ro", password=password), poolclass=NullPool)
    yield engine
    await engine.dispose()
    await _setup(admin_db, None)  # leave it locked, as without a password


async def test_app_ro_reads_shared_tables(ro: AsyncEngine) -> None:
    async with ro.connect() as conn:
        for table in ("events.event", "events.source_health", "ref.company", "market.price_daily"):
            await conn.execute(text(f"SELECT count(*) FROM {table}"))


async def test_app_ro_can_never_write(ro: AsyncEngine) -> None:
    for sql in (
        "UPDATE events.source_health SET items_1h = items_1h",
        "DELETE FROM ref.company WHERE false",
        "CREATE TEMP TABLE scratch (x int)",
        "CREATE TABLE public.scratch (x int)",
    ):
        async with ro.connect() as conn:
            with pytest.raises(DBAPIError):
                await conn.execute(text(sql))
    async with ro.connect() as conn:
        mode = (await conn.execute(text("SHOW default_transaction_read_only"))).scalar_one()
    assert mode == "on"


async def test_app_ro_cannot_impersonate_a_user(ro: AsyncEngine, rw: AsyncEngine) -> None:
    # Row-level security trusts app.user_id, which any role may set: so app_ro must have no
    # privilege at all on per-user tables (review of D-146).
    uid = await create_user(rw)
    for table in ("portfolio.watchlist", "auth.app_user", "crypto.user_key", "ops.setting"):
        async with ro.connect() as conn:
            await conn.execute(text(f"SET app.user_id = '{uid}'"))
            with pytest.raises(DBAPIError, match="permission denied"):
                await conn.execute(text(f"SELECT * FROM {table}"))


async def test_app_ro_holds_nothing_outside_the_shared_tables(
    ro: AsyncEngine, admin_db: AsyncEngine
) -> None:
    async with admin_db.connect() as conn:
        leaks = (
            (
                await conn.execute(
                    text(
                        "SELECT c.oid::regclass::text FROM pg_class c "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE c.relkind IN ('r', 'p', 'v', 'm') "
                        "AND n.nspname NOT IN ('pg_catalog', 'information_schema') "
                        "AND has_table_privilege('app_ro', c.oid, 'SELECT') "
                        "AND (c.relrowsecurity OR n.nspname NOT IN ('events', 'ref', 'market'))"
                    )
                )
            )
            .scalars()
            .all()
        )
    assert leaks == []


async def test_without_a_password_app_ro_cannot_log_in(admin_db: AsyncEngine) -> None:
    await _setup(admin_db, None)
    async with admin_db.connect() as conn:
        can_login = (
            await conn.execute(text("SELECT rolcanlogin FROM pg_roles WHERE rolname = 'app_ro'"))
        ).scalar_one()
    assert can_login is False


async def test_tables_created_later_are_readable_too(
    ro: AsyncEngine, migrator: AsyncEngine
) -> None:
    name = f"events.ro_probe_{secrets.token_hex(4)}"
    async with migrator.begin() as conn:
        await conn.execute(text(f"CREATE TABLE {name} (x int)"))
    try:
        async with ro.connect() as conn:
            await conn.execute(text(f"SELECT * FROM {name}"))
    finally:
        async with migrator.begin() as conn:
            await conn.execute(text(f"DROP TABLE {name}"))
