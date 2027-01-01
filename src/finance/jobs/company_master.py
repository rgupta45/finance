"""Daily company-master jobs (1a.1b, D-141): the SEC ticker list, then OpenFIGI.

The SEC refresh also reads the SEC fund file and closes listings of watched ETFs that are
no longer in it (D-147).

Both are idempotent and run on the slow queue overnight (New York): the SEC refresh at
06:30 UTC, the OpenFIGI fill at 07:00 UTC. The SEC refresh reports to source health as
"sec_tickers", so a refresh that stops running raises the silent-source alarm.
`python -m finance.cli refresh sec|openfigi` runs the same code by hand.
"""

import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncEngine

from finance.core.config import get_config
from finance.core.db import shared_session
from finance.core.logging import correlation_id
from finance.core.queue import Queue, app
from finance.core.settings import get_setting
from finance.ingest import company_master as cm
from finance.ingest import funds, health
from finance.ingest.adapters.openfigi import OpenFigiClient
from finance.ingest.adapters.sec_tickers import EXCHANGE_MIC, SecClient

log = logging.getLogger(__name__)

SOURCE = "sec_tickers"


def _secret(value: object) -> str | None:
    getter = getattr(value, "get_secret_value", None)
    return getter() if callable(getter) else None


async def run_sec_refresh(engine: AsyncEngine | None = None) -> dict[str, int]:
    """Download the SEC list and apply it. Errors are counted against the source."""
    try:
        client = SecClient(_secret(get_config().sec_contact_email))
        parsed = await client.tickers()
        async with shared_session(engine) as session:
            ratio = await get_setting(session, cm.MIN_KEEP_RATIO.key)
            counts = await cm.apply_sync(
                session,
                parsed.listings,
                set(EXCHANGE_MIC.values()),
                datetime.now(UTC).date(),
                min_keep_ratio=ratio,
            )
        fund_file = await client.funds()
        async with shared_session(engine) as session:
            counts["funds_closed"] = await funds.close_gone(
                session, fund_file, datetime.now(UTC).date()
            )
    except Exception as exc:
        log.exception("SEC ticker refresh failed")
        try:
            async with shared_session(engine) as session:
                await health.record_error(session, SOURCE, f"{type(exc).__name__}: {exc}")
        except Exception:
            log.exception("could not record source health for %s", SOURCE)
        raise
    counts["skipped_exchange"] = parsed.skipped_exchange
    counts["skipped_invalid"] = parsed.skipped_invalid
    async with shared_session(engine) as session:
        await health.record_items(session, SOURCE, counts["listings"], [])
    log.info("SEC ticker refresh: %s", counts)
    return counts


async def run_figi_fill(engine: AsyncEngine | None = None) -> dict[str, int]:
    """Map watched companies (and some not yet mapped) to FIGIs."""
    client = OpenFigiClient(_secret(get_config().openfigi_key))
    async with shared_session(engine) as session:
        limit = await get_setting(session, cm.UNMAPPED_PER_RUN.key)
        targets = await cm.figi_targets(session, limit)
    results = await client.map([q for _, q in targets])
    async with shared_session(engine) as session:
        counts = await cm.apply_figi(session, targets, results, datetime.now(UTC).date())
    log.info("OpenFIGI fill: %s", counts)
    return counts


@app.periodic(cron="30 6 * * *", periodic_id="sec_tickers")
@app.task(name="ref.sec_tickers", queue=Queue.SLOW.value, queueing_lock="ref.sec_tickers")
async def sec_tickers(timestamp: int) -> dict[str, int]:
    token = correlation_id.set(uuid.uuid4().hex)
    try:
        return await run_sec_refresh()
    finally:
        correlation_id.reset(token)


@app.periodic(cron="0 7 * * *", periodic_id="openfigi_fill")
@app.task(name="ref.openfigi_fill", queue=Queue.SLOW.value, queueing_lock="ref.openfigi_fill")
async def openfigi_fill(timestamp: int) -> dict[str, int]:
    token = correlation_id.set(uuid.uuid4().hex)
    try:
        return await run_figi_fill()
    finally:
        correlation_id.reset(token)
