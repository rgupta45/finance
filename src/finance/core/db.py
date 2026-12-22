"""Database engine, sessions and user scoping (LLD 3.2).

Every query on private data runs inside `scoped_session`, which binds the transaction to
one user with `set_config(..., is_local => true)`. Row-level security policies read those
values, so the database itself refuses rows that belong to anyone else. The settings are
transaction-local: they vanish at commit or rollback, so a pooled connection never carries
one user's scope into the next request.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from finance.core.config import get_config, sqlalchemy_url

ActingAs = Literal["self", "shared_view", "system"]

_BIND_SCOPE = text(
    "SELECT set_config('app.user_id', :uid, true), set_config('app.mode', :mode, true)"
)


@dataclass(frozen=True)
class UserScope:
    """Whose data a transaction may touch, and in what capacity.

    - self: the user acting on their own data.
    - shared_view: the user viewing data another user shared with them (read-only, D-080).
    - system: a worker acting for this user (e.g. alert routing). Same rows as `self`.
    """

    user_id: UUID
    acting_as: ActingAs = "self"


def make_engine(dsn: str, *, pool_size: int = 5, connect_timeout_s: float = 3.0) -> AsyncEngine:
    """Create an async engine for a `postgresql://` DSN (psycopg 3 driver)."""
    return create_async_engine(
        sqlalchemy_url(dsn),
        pool_size=pool_size,
        pool_pre_ping=True,
        connect_args={"connect_timeout": max(1, int(connect_timeout_s))},
    )


@lru_cache
def get_engine() -> AsyncEngine:
    """The process-wide runtime engine (role app_rw)."""
    config = get_config()
    return make_engine(
        config.database_url.get_secret_value(),
        pool_size=config.db_pool_size,
        connect_timeout_s=config.db_connect_timeout_s,
    )


@asynccontextmanager
async def scoped_session(
    scope: UserScope, engine: AsyncEngine | None = None
) -> AsyncIterator[AsyncSession]:
    """Open a transaction bound to one user. Commits on success, rolls back on error.

    A `shared_view` transaction is also READ ONLY, so a bug elsewhere can't turn a shared
    view into a write, even before row-level security is consulted.
    """
    async with (
        AsyncSession(engine or get_engine(), expire_on_commit=False) as session,
        session.begin(),
    ):
        if scope.acting_as == "shared_view":
            await session.execute(text("SET TRANSACTION READ ONLY"))
        await session.execute(_BIND_SCOPE, {"uid": str(scope.user_id), "mode": scope.acting_as})
        yield session


@asynccontextmanager
async def shared_session(engine: AsyncEngine | None = None) -> AsyncIterator[AsyncSession]:
    """Open a transaction with no user. Row-level security hides every private row."""
    async with (
        AsyncSession(engine or get_engine(), expire_on_commit=False) as session,
        session.begin(),
    ):
        yield session
