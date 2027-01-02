"""Finnhub and press-release polls, run inside the `stream` process (D-144).

They share the stream's ingest pipeline, so its one de-duplication index sees Alpaca,
Finnhub and the wires together: the same story from three sources lands in one cluster,
which is what first-reporter statistics count. Separate processes would only catch exact
copies of each other (the pipeline checks stored fingerprints), not reworded ones.

  - Finnhub company news: every minute, the watch list round-robin within the call budget.
  - Finnhub earnings calendar: every 15 minutes (one call), point in time.
  - Press wires: every minute, each feed with a conditional request.
Each part runs only if configured: Finnhub needs FINNHUB_KEY; the wires need nothing.
"""

import asyncio
import logging
import uuid
from collections import defaultdict
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from finance.core.calendar import NEW_YORK
from finance.core.db import shared_session
from finance.core.logging import correlation_id
from finance.core.settings import get_setting
from finance.ingest import health
from finance.ingest.adapters import finnhub_earnings as earnings
from finance.ingest.adapters.alpaca_news import SeenIds
from finance.ingest.adapters.finnhub import (
    CALENDAR_DAYS_AHEAD,
    CALLS_PER_MINUTE,
    NEWS_SOURCE,
    FinnhubClient,
    FinnhubError,
    FinnhubRateLimited,
    RoundRobin,
    merge_by_id,
    news_window,
    normalize_news,
    recent,
)
from finance.ingest.adapters.press import FEEDS, FeedReader, normalize_press
from finance.ingest.base import NormalizedEvent, RawItem
from finance.ingest.loops import SourceError, report, run_every
from finance.ingest.pipeline import IngestPipeline
from finance.ingest.watchlist import WatchedListing, watched_listings

log = logging.getLogger(__name__)

NEWS_EVERY_S = 60.0
CALENDAR_EVERY_S = 900.0
PRESS_EVERY_S = 60.0
MAX_FAILED_SYMBOLS = 3  # Finnhub errors in one round before the rest wait for next minute

Normalize = Callable[[RawItem], list[NormalizedEvent]]


class NewsPolls:
    def __init__(
        self,
        engine: AsyncEngine,
        pipeline: IngestPipeline,
        lock: asyncio.Lock,
        *,
        finnhub: FinnhubClient | None,
        feeds: FeedReader | None,
    ) -> None:
        self.engine = engine
        self.pipeline = pipeline
        self.lock = lock
        self.finnhub = finnhub
        self.feeds = feeds
        self.seen: defaultdict[str, SeenIds] = defaultdict(SeenIds)
        self.robin = RoundRobin()
        self._press_seeded: set[str] = set()  # wires whose newest release was loaded

    async def newest_releases(self, sources: Sequence[str]) -> dict[str, datetime]:
        """The newest stored release per wire, so a restart doesn't forget a frozen feed."""
        async with shared_session(self.engine) as s:
            rows = await s.execute(
                text(
                    "SELECT source, max(coalesce(published_at, received_at)) FROM events.event "
                    "WHERE source = ANY(:s) GROUP BY source"
                ),
                {"s": list(sources)},
            )
            return {str(r[0]): r[1] for r in rows if r[1] is not None}

    async def watched(self) -> list[WatchedListing]:
        async with shared_session(self.engine) as s:
            return await watched_listings(s)

    async def setting(self, key: str) -> Any:
        async with shared_session(self.engine) as s:
            return await get_setting(s, key)

    async def ingest(
        self, source: str, items: Sequence[RawItem], normalize: Normalize
    ) -> tuple[int, bool]:
        """Store items new to this process. Returns (new, all stored).

        Ids are remembered only when the whole batch went through, so a failed item is
        read and tried again next time (stored ones are no-ops then).
        """
        seen = self.seen[source]
        fresh: list[RawItem] = []
        batch: set[str] = set()
        for item in items:
            if item.source_item_id not in seen and item.source_item_id not in batch:
                batch.add(item.source_item_id)
                fresh.append(item)
        events = [ev for item in fresh for ev in normalize(item)]
        stored_all = True
        if events:
            token = correlation_id.set(uuid.uuid4().hex)
            try:
                async with self.lock:
                    results = await self.pipeline.ingest(source, events)
            finally:
                correlation_id.reset(token)
            stored_all = len(results) == len(events)
        usable = {ev.source_item_id for ev in events}
        for item in fresh:
            if stored_all or item.source_item_id not in usable:
                seen.add(item.source_item_id)
        return len(events), stored_all

    # -- Finnhub company news -------------------------------------------------------------

    def _finnhub(self) -> FinnhubClient:
        if self.finnhub is None:
            raise RuntimeError("Finnhub is not configured")
        return self.finnhub

    async def finnhub_news_once(self, now: datetime | None = None) -> int:
        client = self._finnhub()
        now = now or datetime.now(UTC)
        budget = int(await self.setting(CALLS_PER_MINUTE.key))
        symbols = self.robin.next([x.ticker for x in await self.watched()], budget)
        start, end = news_window(now)
        payloads: list[dict[str, Any]] = []
        failure: FinnhubError | None = None
        failed = 0
        for done, symbol in enumerate(symbols):
            try:
                payloads.extend(await client.company_news(symbol, start, end))
            except FinnhubRateLimited as exc:
                failure = exc
                self.robin.give_back(len(symbols) - done)  # unread ones go first next minute
                break
            except FinnhubError as exc:
                # One symbol failing (a 403 for an uncovered stock, a timeout) mustn't cost
                # the round; several in a row means Finnhub is down, so stop early.
                failure, failed = failure or exc, failed + 1
                if failed >= MAX_FAILED_SYMBOLS:
                    self.robin.give_back(len(symbols) - done - 1)
                    break
        items = [
            RawItem(source=NEWS_SOURCE, source_item_id=str(p["id"]), payload=p, received_at=now)
            for p in merge_by_id(recent(payloads, now))
        ]
        new, stored_all = await self.ingest(NEWS_SOURCE, items, normalize_news)
        if failure is not None:
            raise failure  # after storing what was read
        if stored_all:
            await report(self.engine, health.record_alive, NEWS_SOURCE)
        return new

    # -- Finnhub earnings calendar --------------------------------------------------------

    async def earnings_once(self, now: datetime | None = None) -> int:
        client = self._finnhub()
        now = now or datetime.now(UTC)
        listings = await self.watched()
        added = 0
        if listings:
            days = int(await self.setting(CALENDAR_DAYS_AHEAD.key))
            start, end = earnings.window(now.astimezone(NEW_YORK).date(), days)
            rows = earnings.parse_calendar(await client.earnings_calendar(start, end), listings)
            async with shared_session(self.engine) as s:
                added = await earnings.store_calendar(s, rows, now)
            if added:
                log.info("earnings calendar: %d changed rows for %d listings", added, len(listings))
        if added:
            await report(self.engine, health.record_items, earnings.SOURCE, added, [])
        else:
            await report(self.engine, health.record_alive, earnings.SOURCE)
        return added

    # -- press wires ----------------------------------------------------------------------

    async def press_once(self, now: datetime | None = None) -> int:
        """Read every configured wire. Each feed's failure is booked against that feed."""
        if self.feeds is None:
            raise RuntimeError("press feeds are not configured")
        reader = self.feeds
        now = now or datetime.now(UTC)
        feeds: dict[str, str] = await self.setting(FEEDS.key)
        unseeded = sorted(set(feeds) - self._press_seeded)
        if unseeded:
            try:
                newest = await self.newest_releases(unseeded)
            except Exception as exc:  # retried next minute; reads still run
                log.warning("press: newest stored releases unavailable: %s", type(exc).__name__)
            else:
                for source in unseeded:
                    reader.seed_newest(source, newest.get(source))
                self._press_seeded |= set(unseeded)
        total = 0
        for source, url in sorted(feeds.items()):
            try:
                items = await reader.read(source, url, now)
                stored_all = True
                if items:
                    new, stored_all = await self.ingest(source, items, normalize_press)
                    total += new
                if stored_all:
                    await report(self.engine, health.record_alive, source)
            except Exception as exc:
                # Source errors carry a key-free message; anything else only its type.
                message = str(exc) if isinstance(exc, SourceError) else type(exc).__name__
                log.warning("%s failed: %s", source, message)
                await report(self.engine, health.record_error, source, message)
        return total

    # -- loops ----------------------------------------------------------------------------

    def loops(self, stop: asyncio.Event) -> list[Any]:
        out: list[Any] = []
        if self.finnhub is not None:
            e = self.engine
            out.append(run_every(e, NEWS_EVERY_S, self.finnhub_news_once, NEWS_SOURCE, stop))
            out.append(run_every(e, CALENDAR_EVERY_S, self.earnings_once, earnings.SOURCE, stop))
        if self.feeds is not None:
            out.append(run_every(self.engine, PRESS_EVERY_S, self.press_once, "press_feeds", stop))
        return out
