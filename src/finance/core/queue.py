"""Procrastinate job queue (LLD 2.2). Jobs live in Postgres, in the `procrastinate` schema.

Conventions (LLD 2.2):
  - Every task is idempotent, and its arguments are IDs and small scalars, never payloads.
    `defer` enforces this.
  - Every job carries the current correlation id, so its logs join the request's logs.
  - Use `lock` / `queueing_lock` keys to avoid duplicate concurrent work,
    e.g. lock=f"risk:{company_id}".

Workers: `procrastinate --app=finance.core.queue.app worker --queues=...` (deploy/compose.yml).
"""

import uuid
from enum import StrEnum
from typing import Any

import procrastinate

from finance.core.config import get_config
from finance.core.logging import correlation_id


class Queue(StrEnum):
    FAST = "fast"  # signal processing, risk evaluation, propagation: start < 200 ms
    ALERT = "alert"  # alert dispatch and escalation: start < 200 ms
    INBOUND = "inbound"  # WhatsApp and voice webhooks: < 1 s
    LLM = "llm"  # Claude calls: best effort, ~10 s
    POLL = "poll"  # one periodic task per polled source
    SLOW = "slow"  # nightly and monthly jobs
    BATCH = "batch"  # Message Batches API and other bulk work


ALL_QUEUES = tuple(q.value for q in Queue)
SCHEMA = "procrastinate"

# Modules that define tasks. Strings, so core never imports jobs (dependency rule).
TASK_MODULES = [
    "finance.jobs.ping",
    "finance.jobs.source_health",
    "finance.jobs.company_master",
    "finance.jobs.regulatory",
]


def make_connector(dsn: str) -> procrastinate.PsycopgConnector:
    """Async psycopg connector whose connections look up the queue tables in their schema."""
    return procrastinate.PsycopgConnector(
        conninfo=dsn,
        kwargs={"options": f"-c search_path={SCHEMA}"},
        min_size=1,
        max_size=4,
    )


app = procrastinate.App(
    connector=make_connector(get_config().database_url.get_secret_value()),
    import_paths=TASK_MODULES,
)

_SCALAR = (str, int, float, bool, type(None))


def _check_args(args: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in args.items():
        if isinstance(value, uuid.UUID):
            value = str(value)
        if not isinstance(value, _SCALAR) or (isinstance(value, str) and len(value) > 200):
            raise TypeError(f"task argument {key!r} must be an ID or small scalar, not a payload")
        out[key] = value
    return out


async def defer(
    task: procrastinate.tasks.Task[Any, Any, Any],
    *,
    lock: str | None = None,
    queueing_lock: str | None = None,
    **args: Any,
) -> int:
    """Queue `task` with ID-only arguments and the current correlation id. Returns the job id."""
    kwargs = _check_args(args)
    kwargs["correlation_id"] = correlation_id.get() or uuid.uuid4().hex
    deferrer = task.configure(lock=lock, queueing_lock=queueing_lock)
    return await deferrer.defer_async(**kwargs)
