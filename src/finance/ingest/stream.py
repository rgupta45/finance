"""The `stream` container: the real-time news sources (LLD 2.1, D-108, D-142, D-144).

    python -m finance.ingest.stream

Loops in one process, sharing one ingest pipeline (one de-duplication index), so the same
story from different sources forms one cluster:
  - Alpaca: the live news socket for the top stocks on the watch list; the news poll,
    every minute, for every watched stock (a safety net for the socket); daily bars;
  - Finnhub company news and earnings calendar, and the press-release wires (polls.py).
They live here, not in the job worker, so this is the only container holding the Alpaca
and Finnhub keys. Each source runs only if its key is configured (the wires need none).

Stops cleanly on SIGTERM/SIGINT. Touches /tmp/finance-stream.alive every few seconds for
the container health check. A source without its key logs an error and reports it to
source health (so the silent-source alarm fires) instead of crash-looping.
"""

import asyncio
import logging
import signal
import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from finance.core.config import get_config
from finance.core.db import get_engine, shared_session
from finance.core.logging import configure_logging, correlation_id
from finance.core.settings import get_setting
from finance.ingest import health
from finance.ingest.adapters import alpaca_bars as bars
from finance.ingest.adapters.alpaca import (
    BARS_FEED,
    STREAM_MAX_SYMBOLS,
    AlpacaClient,
    AlpacaError,
    Credentials,
    alpaca_symbol,
)
from finance.ingest.adapters.alpaca_news import (
    SOURCE,
    STREAM_HEALTH,
    NewsStream,
    PollCursor,
    SeenIds,
    fresh_items,
    normalize_news,
)
from finance.ingest.adapters.finnhub import NEWS_SOURCE as FINNHUB_NEWS
from finance.ingest.adapters.finnhub import FinnhubClient
from finance.ingest.adapters.finnhub_earnings import SOURCE as FINNHUB_EARNINGS
from finance.ingest.adapters.press import FeedReader
from finance.ingest.loops import report, run_every, wait_or_stop
from finance.ingest.pipeline import IngestPipeline
from finance.ingest.polls import NewsPolls
from finance.ingest.watchlist import WatchedListing, split_for_stream, watched_listings

log = logging.getLogger(__name__)

ALIVE_FILE = Path("/tmp/finance-stream.alive")  # noqa: S108 - a tmpfs in the container
ALIVE_EVERY_S = 10.0
POLL_EVERY_S = 60.0
BARS_CHECK_EVERY_S = 300.0


class StreamService:
    def __init__(
        self,
        engine: AsyncEngine,
        client: AlpacaClient,
        creds: Credentials,
        *,
        pipeline: IngestPipeline | None = None,
        lock: asyncio.Lock | None = None,
    ) -> None:
        self.engine = engine
        self.client = client
        self.creds = creds
        self.pipeline = pipeline or IngestPipeline(engine)
        # One ingest at a time: every loop in this process shares the index.
        self.lock = lock or asyncio.Lock()
        self.seen = SeenIds()
        self.cursor = PollCursor()
        self.bars_done_for: date | None = None  # session whose bars this process fetched

    async def watched(self) -> list[WatchedListing]:
        async with shared_session(self.engine) as s:
            return await watched_listings(s)

    async def setting(self, key: str) -> Any:
        async with shared_session(self.engine) as s:
            return await get_setting(s, key)

    async def ingest(
        self, health_source: str, payloads: Sequence[dict[str, Any]]
    ) -> tuple[int, bool]:
        """Normalize and store payloads new to this process.

        Returns (how many were new, whether all of them were stored). Ids are remembered
        only when the whole batch went through, so a failed item is fetched and tried again
        (stored ones are no-ops the second time).
        """
        raw = fresh_items(payloads, self.seen, datetime.now(UTC))
        events = [ev for item in raw for ev in normalize_news(item)]
        stored_all = True
        if events:
            token = correlation_id.set(uuid.uuid4().hex)
            try:
                async with self.lock:
                    results = await self.pipeline.ingest(health_source, events)
            finally:
                correlation_id.reset(token)
            stored_all = len(results) == len(events)  # failures are logged and counted
        usable = {ev.source_item_id for ev in events}
        for item in raw:
            # Items that produce no event (no id, no text) would never succeed: skip them.
            if stored_all or item.source_item_id not in usable:
                self.seen.add(item.source_item_id)
        return len(events), stored_all

    # -- the live socket ------------------------------------------------------------------

    async def stream_symbols(self) -> list[str]:
        cap = int(await self.setting(STREAM_MAX_SYMBOLS.key))
        top, _ = split_for_stream(await self.watched(), cap)
        return sorted({alpaca_symbol(x.ticker) for x in top})

    def news_stream(self) -> NewsStream:
        async def on_items(items: list[dict[str, Any]]) -> None:
            # A failed item isn't remembered, so the next poll (which covers these stocks
            # too) fetches and stores it.
            await self.ingest(STREAM_HEALTH, items)

        async def on_alive() -> None:
            await report(self.engine, health.record_alive, STREAM_HEALTH)

        async def on_error(message: str) -> None:
            await report(self.engine, health.record_error, STREAM_HEALTH, message)

        return NewsStream(
            creds=self.creds,
            symbols=self.stream_symbols,
            on_items=on_items,
            on_alive=on_alive,
            on_error=on_error,
        )

    # -- the minute poll ------------------------------------------------------------------

    async def resume_cursor(self) -> None:
        """Resume from the last successful poll, so a restart neither misses nor re-reads.

        That is the poll's own health record (`alpaca_news`: only the poll reports under
        that name; the socket reports as `alpaca_news_stream`). Not the newest stored item:
        socket items for the top stocks could be newer than what the poll has covered.
        """
        async with shared_session(self.engine) as s:
            self.cursor.resume_from = (
                await s.execute(
                    text("SELECT last_item_at FROM events.source_health WHERE source = :s"),
                    {"s": SOURCE},
                )
            ).scalar()

    async def poll_once(self) -> int:
        requested_at = datetime.now(UTC)
        symbols = sorted({alpaca_symbol(x.ticker) for x in await self.watched()})
        new = 0
        if symbols:
            payloads = await self.client.news(symbols, self.cursor.start(requested_at))
            new, stored_all = await self.ingest(SOURCE, payloads)
            if not stored_all:
                # Errors are already recorded per item; read this window again next time.
                log.warning("news poll: some items failed to store; retrying next poll")
                return new
        self.cursor.mark_polled(requested_at)
        await report(self.engine, health.record_alive, SOURCE)
        return new

    # -- daily bars -----------------------------------------------------------------------

    async def bars_once(self, now: datetime | None = None) -> int:
        """Fetch and store bars when the latest closed session isn't stored yet."""
        now = now or datetime.now(UTC)
        listings = await self.watched()
        due = bars.due_session(now)
        count = 0
        # Once per session per process: a ticker Alpaca has no bars for (delisted, renamed)
        # would otherwise be fetched again every few minutes.
        if listings and self.bars_done_for != due:
            async with shared_session(self.engine) as s:
                stored = await bars.latest_stored(s, [x.listing_id for x in listings])
            if stored is None or stored < due:
                start, end = bars.fetch_window(due)
                feed = str(await self.setting(BARS_FEED.key))
                symbols = sorted({alpaca_symbol(x.ticker) for x in listings})
                fetched = await self.client.daily_bars(symbols, start, end, feed)
                parsed = bars.parse_bars(fetched, listings)
                async with shared_session(self.engine) as s:
                    count = await bars.upsert_bars(s, parsed)
                log.info("daily bars: %d for %d listings up to %s", count, len(listings), due)
            self.bars_done_for = due
        if count:
            await report(self.engine, health.record_items, bars.SOURCE, count, [])
        else:
            await report(self.engine, health.record_alive, bars.SOURCE)
        return count

    # -- loops ----------------------------------------------------------------------------

    async def every(
        self,
        seconds: float,
        fn: Callable[[], Awaitable[Any]],
        health_source: str,
        stop: asyncio.Event,
    ) -> None:
        """Run `fn` every `seconds` until `stop`; failures go to the source's health."""
        await run_every(self.engine, seconds, fn, health_source, stop, expected=(AlpacaError,))

    async def run(self, stop: asyncio.Event) -> None:
        """The Alpaca loops. The caller has loaded the shared pipeline's index."""
        await self.resume_cursor()
        await asyncio.gather(
            self.news_stream().run(stop),
            self.every(POLL_EVERY_S, self.poll_once, SOURCE, stop),
            self.every(BARS_CHECK_EVERY_S, self.bars_once, bars.SOURCE, stop),
        )


async def keep_alive_file(stop: asyncio.Event, path: Path = ALIVE_FILE) -> None:
    while not stop.is_set():
        path.touch()
        await wait_or_stop(stop, ALIVE_EVERY_S)


async def main() -> None:
    config = get_config()
    configure_logging(config.log_level, json_output=config.log_json)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    engine = get_engine()
    pipeline = IngestPipeline(engine)
    lock = asyncio.Lock()
    closers: list[Callable[[], Awaitable[None]]] = []
    loops: list[Awaitable[Any]] = [keep_alive_file(stop)]
    try:
        await pipeline.load_index()
        if config.alpaca_key is None or config.alpaca_secret is None:
            log.error("ALPACA_KEY / ALPACA_SECRET not set: Alpaca sources are off")
            for source in (SOURCE, STREAM_HEALTH, bars.SOURCE):
                await report(engine, health.record_error, source, "Alpaca keys not configured")
        else:
            creds = Credentials(config.alpaca_key, config.alpaca_secret)
            client = AlpacaClient(creds)
            closers.append(client.aclose)
            service = StreamService(engine, client, creds, pipeline=pipeline, lock=lock)
            loops.append(service.run(stop))
        finnhub: FinnhubClient | None = None
        if config.finnhub_key is None:
            log.error("FINNHUB_KEY not set: Finnhub sources are off")
            for source in (FINNHUB_NEWS, FINNHUB_EARNINGS):
                await report(engine, health.record_error, source, "Finnhub key not configured")
        else:
            finnhub = FinnhubClient(config.finnhub_key)
            closers.append(finnhub.aclose)
        feeds = FeedReader()
        closers.append(feeds.aclose)
        polls = NewsPolls(engine, pipeline, lock, finnhub=finnhub, feeds=feeds)
        loops.extend(polls.loops(stop))
        await asyncio.gather(*loops)
    finally:
        for close in closers:
            await close()
        await engine.dispose()
        log.info("stream stopped")


if __name__ == "__main__":
    asyncio.run(main())
