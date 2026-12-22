"""Integration: a job deferred to the real Postgres queue is run by a worker."""

import os
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from finance.core.config import sqlalchemy_url
from finance.core.queue import app, defer
from finance.jobs.ping import ping

pytestmark = pytest.mark.integration


async def test_deferred_ping_is_executed_by_a_worker() -> None:
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        pytest.skip("DATABASE_URL not set")
    note = uuid4().hex
    async with app.open_async():
        job_id = await defer(ping, note=note)
        await app.run_worker_async(queues=["fast"], wait=False)
    engine = create_async_engine(sqlalchemy_url(dsn), poolclass=NullPool)
    try:
        async with engine.connect() as c:
            status = await c.execute(
                text("SELECT status FROM procrastinate.procrastinate_jobs WHERE id = :id"),
                {"id": job_id},
            )
            assert status.scalar() == "succeeded"
    finally:
        await engine.dispose()
