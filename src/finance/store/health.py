"""Database health checks used by the API's /health endpoint."""

from dataclasses import dataclass

import psycopg


@dataclass(frozen=True)
class DbHealth:
    """Result of a database check. `age_version` is None when AGE is not installed."""

    ok: bool
    server_version: str | None
    age_version: str | None
    error: str | None = None


async def check_database(dsn: str, timeout_s: float) -> DbHealth:
    """Connect, run a trivial query and report the PostgreSQL and Apache AGE versions."""
    try:
        async with await psycopg.AsyncConnection.connect(
            dsn, connect_timeout=max(1, int(timeout_s))
        ) as conn:
            cur = await conn.execute("SHOW server_version")
            server = await cur.fetchone()
            cur = await conn.execute("SELECT extversion FROM pg_extension WHERE extname = 'age'")
            age = await cur.fetchone()
    except (psycopg.Error, OSError) as exc:
        # Report the error class only: messages can contain connection details.
        return DbHealth(ok=False, server_version=None, age_version=None, error=type(exc).__name__)
    return DbHealth(
        ok=True,
        server_version=str(server[0]) if server else None,
        age_version=str(age[0]) if age else None,
    )
