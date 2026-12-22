"""Fixtures for isolation tests: real PostgreSQL, real roles, real row-level security.

Needs the stack running with migrations applied (`make up`), and in the environment:
  DATABASE_URL          role app_rw (what the app uses; RLS applies)
  MIGRATE_DATABASE_URL  role app_migrate (to create throwaway test tables)
  ADMIN_DATABASE_URL    superuser (catalog checks only)
"""

import os
from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from finance.core.config import sqlalchemy_url
from finance.core.db import UserScope, scoped_session


def _engine(var: str) -> AsyncEngine:
    dsn = os.environ.get(var)
    if not dsn:
        pytest.skip(f"{var} not set")
    return create_async_engine(sqlalchemy_url(dsn), poolclass=NullPool)


@pytest.fixture
async def rw() -> AsyncIterator[AsyncEngine]:
    engine = _engine("DATABASE_URL")
    yield engine
    await engine.dispose()


@pytest.fixture
async def migrator() -> AsyncIterator[AsyncEngine]:
    engine = _engine("MIGRATE_DATABASE_URL")
    yield engine
    await engine.dispose()


@pytest.fixture
async def admin_db() -> AsyncIterator[AsyncEngine]:
    engine = _engine("ADMIN_DATABASE_URL")
    yield engine
    await engine.dispose()


async def create_user(rw: AsyncEngine, role: str = "member") -> UUID:
    """Create a user the way the app will: in a system-scoped transaction for the new id."""
    uid = uuid4()
    async with scoped_session(UserScope(uid, "system"), rw) as s:
        await s.execute(
            text(
                "INSERT INTO auth.app_user (user_id, role, enc_display_name) "
                "VALUES (:uid, :role, '\\x00'::bytea)"
            ),
            {"uid": uid, "role": role},
        )
    return uid
