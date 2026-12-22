"""Integration: the real PostgreSQL + AGE container (run `make up` first)."""

import asyncio
import os

import pytest

from finance.store.health import check_database

pytestmark = pytest.mark.integration


def test_database_has_age_extension() -> None:
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        pytest.skip("DATABASE_URL not set")
    result = asyncio.run(check_database(dsn, timeout_s=5))
    assert result.ok, result.error
    assert result.server_version is not None and result.server_version.startswith("18")
    assert result.age_version == "1.8.0"
