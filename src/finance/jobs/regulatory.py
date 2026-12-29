"""Polls for SEC filings and trading halts, run by the job worker (C1, D-042, D-121, D-143).

Two periodic tasks on the `poll` queue, scheduled every minute; each decides whether this
minute is due (every minute in the hours that matter, every 10 minutes otherwise). They run
in the worker, not the stream container: neither needs a key, and the worker already has
the SEC contact email.

Both keep a little state in the worker process (what they have seen, how far back to read)
and share one ingest pipeline, so one de-duplication index, behind one lock. A restart
rebuilds that from the database. A `lock` per task keeps a slow poll from overlapping the
next one.

Health: a successful poll reports life (`record_alive`), items or not; failures are
recorded as errors. So a silent source means a broken feed, never a quiet day.
"""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from finance.core.config import get_config
from finance.core.db import get_engine, shared_session
from finance.core.logging import correlation_id
from finance.core.queue import Queue, app
from finance.ingest import health
from finance.ingest.adapters import edgar_latest as edgar
from finance.ingest.adapters import halts
from finance.ingest.adapters.sec_tickers import SecClient
from finance.ingest.base import NormalizedEvent
from finance.ingest.pipeline import IngestPipeline
from finance.ingest.watchlist import watched_listings

log = logging.getLogger(__name__)


@dataclass
class Runtime:
    """Per-process state for the two polls."""

    engine: AsyncEngine
    pipeline: IngestPipeline
    lock: asyncio.Lock
    edgar_poller: edgar.EdgarPoller | None = None
    halts_poller: halts.HaltsPoller | None = None


_runtime: Runtime | None = None
_runtime_lock = asyncio.Lock()  # both tasks start in the same minute: build it once


async def runtime(engine: AsyncEngine | None = None) -> Runtime:
    global _runtime
    async with _runtime_lock:
        if _runtime is None:
            eng = engine or get_engine()
            pipeline = IngestPipeline(eng)
            await pipeline.load_index()
            _runtime = Runtime(eng, pipeline, asyncio.Lock())
    return _runtime


def _ingester(
    rt: Runtime, source: str
) -> Callable[[Sequence[NormalizedEvent]], Awaitable[set[str]]]:
    """Store events one by one, so the poller learns exactly which went through."""

    async def ingest(events: Sequence[NormalizedEvent]) -> set[str]:
        went: set[str] = set()
        async with rt.lock:  # one ingest at a time: the polls share the index
            for ev in events:
                if await rt.pipeline.ingest(source, [ev]):
                    went.add(ev.source_item_id)
        return went

    return ingest


async def recent_ids(engine: AsyncEngine, source: str, since: datetime) -> list[str]:
    """Ids this source stored recently: a restarted poller skips them, instead of passing
    old items through the pipeline again (which would count hours of "lag")."""
    async with shared_session(engine) as s:
        rows = await s.execute(
            text(
                "SELECT source_item_id FROM events.event "
                "WHERE source = :s AND received_at > :since ORDER BY received_at"
            ),
            {"s": source, "since": since},
        )
        return [r[0] for r in rows]


async def _report(engine: AsyncEngine, fn: Callable[..., Awaitable[None]], *args: Any) -> None:
    try:
        async with shared_session(engine) as session:
            await fn(session, *args)
    except Exception:
        log.exception("could not record source health for %s", args[0])


async def watched_ciks(engine: AsyncEngine) -> set[str]:
    """CIKs of the companies behind the watched listings."""
    async with shared_session(engine) as s:
        ids = [w.listing_id for w in await watched_listings(s)]
        if not ids:
            return set()
        rows = await s.execute(
            text(
                "SELECT DISTINCT i.value FROM ref.listing l JOIN ref.identifier i "
                "ON i.company_id = l.company_id AND i.scheme = 'cik' "
                "AND i.valid_to IS NULL AND i.known_to IS NULL "
                "WHERE l.listing_id = ANY(:ids)"
            ),
            {"ids": ids},
        )
        return {r[0] for r in rows}


async def watched_tickers(engine: AsyncEngine) -> set[str]:
    async with shared_session(engine) as s:
        return {w.ticker for w in await watched_listings(s)}


async def _last_success(engine: AsyncEngine, source: str) -> datetime | None:
    async with shared_session(engine) as s:
        result = await s.execute(
            text("SELECT last_item_at FROM events.source_health WHERE source = :s"),
            {"s": source},
        )
        value: datetime | None = result.scalar()
        return value


async def poll_edgar(
    scheduled: datetime,
    *,
    now: datetime | None = None,
    rt: Runtime | None = None,
    fetch: edgar.Fetch | None = None,
) -> edgar.PollResult | None:
    """One EDGAR poll if the scheduled minute is due. None when it isn't."""
    if not edgar.poll_due(scheduled):
        return None
    now = now or datetime.now(UTC)
    rt = rt or await runtime()
    try:
        if rt.edgar_poller is None:
            if fetch is None:
                email = get_config().sec_contact_email
                client = SecClient(email.get_secret_value() if email else None)
                fetch = client.get_bytes
            poller = edgar.EdgarPoller(fetch=fetch, ingest=_ingester(rt, edgar.SOURCE))
            poller.cursor.resume_from = await _last_success(rt.engine, edgar.SOURCE)
            for item in await recent_ids(rt.engine, edgar.SOURCE, now - timedelta(days=2)):
                poller.seen.add(item)
            rt.edgar_poller = poller
        ciks = await watched_ciks(rt.engine)
        if not ciks:
            await _report(rt.engine, health.record_alive, edgar.SOURCE)
            return edgar.PollResult()
        result = await rt.edgar_poller.poll(ciks, now)
    except Exception as exc:
        log.exception("EDGAR poll failed")
        await _report(rt.engine, health.record_error, edgar.SOURCE, f"{type(exc).__name__}: {exc}")
        raise
    if not result.complete:
        await _report(
            rt.engine,
            health.record_error,
            edgar.SOURCE,
            f"feed outran {edgar.MAX_PAGES} pages: filings may be missing",
        )
    if result.given_up:
        await _report(
            rt.engine,
            health.record_error,
            edgar.SOURCE,
            f"gave up on {len(result.given_up)} filing(s) after repeated store failures",
        )
    if not result.failed:
        await _report(rt.engine, health.record_alive, edgar.SOURCE)
    log.info(
        "EDGAR poll: %d filings read, %d stored for watched companies",
        result.fetched,
        result.stored,
    )
    return result


async def poll_halts(
    scheduled: datetime,
    *,
    now: datetime | None = None,
    rt: Runtime | None = None,
    fetch: Callable[[], Awaitable[bytes]] | None = None,
) -> int | None:
    """One halts poll if the scheduled minute is due: events handed to the pipeline, or None."""
    if not halts.poll_due(scheduled):
        return None
    now = now or datetime.now(UTC)
    rt = rt or await runtime()
    try:
        if rt.halts_poller is None:
            hp = halts.HaltsPoller(
                fetch=fetch or halts.fetch_feed, ingest=_ingester(rt, halts.SOURCE)
            )
            for item in await recent_ids(rt.engine, halts.SOURCE, now - timedelta(days=7)):
                hp.seen.add(item)
            rt.halts_poller = hp
        tickers = await watched_tickers(rt.engine)
        if not tickers:
            await _report(rt.engine, health.record_alive, halts.SOURCE)
            return 0
        count, ok = await rt.halts_poller.poll(tickers, now)
    except Exception as exc:
        log.exception("halts poll failed")
        await _report(rt.engine, health.record_error, halts.SOURCE, f"{type(exc).__name__}: {exc}")
        raise
    if ok:
        await _report(rt.engine, health.record_alive, halts.SOURCE)
    return count


def _at(timestamp: int) -> datetime:
    return datetime.fromtimestamp(timestamp, UTC)


@app.periodic(cron="* * * * *", periodic_id="sec_edgar")
@app.task(
    name="ingest.sec_edgar",
    queue=Queue.POLL.value,
    queueing_lock="ingest.sec_edgar",
    lock="ingest.sec_edgar",
)
async def sec_edgar(timestamp: int) -> int:
    token = correlation_id.set(uuid.uuid4().hex)
    try:
        result = await poll_edgar(_at(timestamp))
        return 0 if result is None else result.stored
    finally:
        correlation_id.reset(token)


@app.periodic(cron="* * * * *", periodic_id="nasdaq_halts")
@app.task(
    name="ingest.nasdaq_halts",
    queue=Queue.POLL.value,
    queueing_lock="ingest.nasdaq_halts",
    lock="ingest.nasdaq_halts",
)
async def nasdaq_halts(timestamp: int) -> int:
    token = correlation_id.set(uuid.uuid4().hex)
    try:
        return await poll_halts(_at(timestamp)) or 0
    finally:
        correlation_id.reset(token)
