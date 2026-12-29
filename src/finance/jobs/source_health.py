"""Every minute: judge each source's health and report it (LLD 7.2, D-126, D-140).

Status changes are stored (events.source_health) and logged. Then the healthchecks.io
"sources" check is pinged: success while no source is silent, /fail while any is, so the
owner gets an email when a feed goes quiet and another when it recovers. Phone alerts for
this arrive with alerting (milestone 1a.3).

The ping says which sources are silent (names only). A failed ping is logged and doesn't
fail the job: healthchecks.io itself alarms when pings stop arriving.
"""

import logging
import uuid

import httpx

from finance.core.config import get_config
from finance.core.db import shared_session
from finance.core.logging import correlation_id
from finance.core.queue import Queue, app
from finance.ingest import health

log = logging.getLogger(__name__)

PING_TIMEOUT_S = 10.0


async def ping_healthchecks(
    url: str, silent: list[str], transport: httpx.AsyncBaseTransport | None = None
) -> bool:
    """Ping the check: `url` when all is well, `url/fail` with the silent sources if not."""
    target = f"{url.rstrip('/')}/fail" if silent else url
    body = ("silent: " + ", ".join(silent)) if silent else "all sources ok"
    try:
        async with httpx.AsyncClient(timeout=PING_TIMEOUT_S, transport=transport) as client:
            response = await client.post(target, content=body.encode())
        response.raise_for_status()
    except httpx.HTTPError as exc:
        # The URL holds the check's secret id: log the error class only.
        log.warning("healthchecks ping failed: %s", type(exc).__name__)
        return False
    return True


@app.periodic(cron="* * * * *", periodic_id="source_health")
@app.task(name="ops.source_health", queue=Queue.POLL.value, queueing_lock="ops.source_health")
async def check_sources(timestamp: int) -> list[str]:
    """Evaluate all registered sources; return the names of the silent ones."""
    token = correlation_id.set(uuid.uuid4().hex)
    try:
        async with shared_session() as session:
            await health.evaluate_all(session)
            statuses = await health.current_statuses(session)
        registered = health.registered()
        silent = sorted(s for s, st in statuses.items() if st == "silent" and s in registered)
        url = get_config().healthchecks_sources_url
        if url is not None and url.get_secret_value():
            await ping_healthchecks(url.get_secret_value(), silent)
        return silent
    finally:
        correlation_id.reset(token)
