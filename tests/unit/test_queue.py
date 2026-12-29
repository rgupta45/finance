"""Queue conventions (LLD 2.2), using Procrastinate's in-memory connector."""

from uuid import uuid4

import pytest
from procrastinate import testing

from finance.core.logging import correlation_id
from finance.core.queue import ALL_QUEUES, app, defer
from finance.jobs.ping import ping


def test_queue_names_match_the_lld() -> None:
    assert set(ALL_QUEUES) == {"fast", "alert", "inbound", "llm", "poll", "slow", "batch"}


async def test_defer_adds_correlation_id_and_lock() -> None:
    connector = testing.InMemoryConnector()
    with app.replace_connector(connector):
        token = correlation_id.set("req-abcdef12")
        try:
            await defer(ping, lock="ops:ping", note="hi", user_id=uuid4())
        finally:
            correlation_id.reset(token)
        (job,) = connector.jobs.values()
        assert job["queue_name"] == "fast"
        assert job["lock"] == "ops:ping"
        assert job["args"]["correlation_id"] == "req-abcdef12"
        assert isinstance(job["args"]["user_id"], str)


@pytest.mark.parametrize("bad", [{"payload": {"a": 1}}, {"items": [1, 2]}, {"text": "x" * 500}])
async def test_defer_rejects_payloads(bad: dict[str, object]) -> None:
    with app.replace_connector(testing.InMemoryConnector()), pytest.raises(TypeError):
        await defer(ping, **bad)  # type: ignore[arg-type]


async def test_worker_runs_ping() -> None:
    connector = testing.InMemoryConnector()
    with app.replace_connector(connector):
        await defer(ping, note="x")
        await app.run_worker_async(queues=["fast"], wait=False)
        # The worker also defers periodic tasks (ops.source_health); look at the ping only.
        (job,) = [j for j in connector.jobs.values() if j["task_name"] == "ops.ping"]
        assert job["status"] == "succeeded"
