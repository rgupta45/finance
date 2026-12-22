"""A trivial task that proves the queue and worker are wired up end to end."""

import logging

from finance.core.logging import correlation_id as current_correlation_id
from finance.core.queue import Queue, app

log = logging.getLogger(__name__)


@app.task(name="ops.ping", queue=Queue.FAST.value)
async def ping(*, correlation_id: str, note: str = "") -> str:
    """Log and return "pong". Idempotent: it has no side effects."""
    token = current_correlation_id.set(correlation_id)
    try:
        log.info("ping %s", note)
        return "pong"
    finally:
        current_correlation_id.reset(token)
