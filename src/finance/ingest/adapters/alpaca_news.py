"""Alpaca news (Benzinga wire): live socket for the top stocks, minute poll for all (D-108).

One source name, `alpaca_news`, for both paths: an item has the same Alpaca id whichever
path brings it, so the second copy is a no-op (unique (source, source_item_id)). The poll
therefore covers *every* watched stock, streamed ones included, as a safety net when the
socket is down; the socket only makes the top stocks seconds-fast.

Health is reported under two names (sources.py): `alpaca_news` (the poll) and
`alpaca_news_stream` (the socket), so a dead socket is noticed even while polls work.
"""

import asyncio
import json
import logging
import random
import re
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol

from finance.ingest.adapters.alpaca import (
    NEWS_STREAM_URL,
    AlpacaClient,
    Credentials,
    from_alpaca_symbol,
)
from finance.ingest.base import EventKind, HeartbeatRule, NormalizedEvent, RawItem
from finance.ingest.normalize import extract_numbers
from finance.ingest.sources import SOURCE_RULES

log = logging.getLogger(__name__)

SOURCE = "alpaca_news"
STREAM_HEALTH = "alpaca_news_stream"
_TAGS = re.compile(r"<[^>]+>")


def _when(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        ts = datetime.fromisoformat(value)
    except ValueError:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def normalize_news(item: RawItem) -> list[NormalizedEvent]:
    """One Alpaca news object (REST or socket, same fields) -> one event. Pure."""
    p = item.payload
    if p.get("id") is None or not (p.get("headline") or p.get("summary")):
        return []
    title = str(p.get("headline") or "").strip() or None
    body = str(p.get("summary") or "").strip()
    if not body and p.get("content"):
        body = " ".join(_TAGS.sub(" ", str(p["content"])).split())
    # Back to the SEC form our listings use (BRK.B -> BRK-B), so tickers match.
    symbols = [from_alpaca_symbol(str(s)) for s in p.get("symbols") or [] if str(s).strip()]
    published = _when(p.get("created_at"))
    if published is not None and published > item.received_at:
        published = item.received_at  # clock skew: never "published in the future"
    return [
        NormalizedEvent(
            source=SOURCE,
            source_item_id=str(p["id"]),
            kind=EventKind.NEWS,
            published_at=published,
            received_at=item.received_at,
            title=title,
            body=body or None,
            url=str(p["url"]) if p.get("url") else None,
            numbers=extract_numbers(f"{title or ''}\n{body}"),
            tickers=symbols,
            raw=dict(p),
        )
    ]


class SeenIds:
    """Recently handled Alpaca ids, so the minute poll doesn't re-run known items."""

    def __init__(self, capacity: int = 20_000) -> None:
        self._ids: OrderedDict[str, None] = OrderedDict()
        self._capacity = capacity

    def __contains__(self, item_id: object) -> bool:
        return item_id in self._ids

    def add(self, item_id: str) -> None:
        self._ids[item_id] = None
        self._ids.move_to_end(item_id)
        while len(self._ids) > self._capacity:
            self._ids.popitem(last=False)


@dataclass
class PollCursor:
    """Where the next poll starts.

    Normally just before the last successful poll (`overlap` re-reads a few minutes, as an
    item can be indexed after newer ones; `SeenIds` and the unique key make that free). At
    start-up, just before the newest stored item. Never more than `max_catchup` back.
    The live socket doesn't move it: its items are only for the top stocks, so letting it
    advance the cursor could skip news for the polled ones.
    """

    resume_from: datetime | None = None
    polled_at: datetime | None = None
    overlap: timedelta = timedelta(minutes=5)
    max_catchup: timedelta = timedelta(hours=24)
    first_lookback: timedelta = timedelta(hours=1)

    def start(self, now: datetime) -> datetime:
        base = self.polled_at or self.resume_from
        begin = now - self.first_lookback if base is None else base - self.overlap
        return max(begin, now - self.max_catchup)

    def mark_polled(self, requested_at: datetime) -> None:
        """Call after a poll succeeded, with the time its request started."""
        self.polled_at = requested_at


def fresh_items(
    payloads: Sequence[dict[str, Any]], seen: SeenIds, received_at: datetime
) -> list[RawItem]:
    """Payloads not handled yet, as RawItems (each id once).

    Doesn't mark them seen: the caller does that only once they are stored, so an item
    that failed to store is fetched and tried again.
    """
    out: list[RawItem] = []
    batch: set[str] = set()
    for p in payloads:
        item_id = str(p.get("id", ""))
        if not item_id or item_id in seen or item_id in batch:
            continue
        batch.add(item_id)
        out.append(
            RawItem(source=SOURCE, source_item_id=item_id, payload=p, received_at=received_at)
        )
    return out


# --- the live socket ---------------------------------------------------------------------


class WebSocket(Protocol):
    async def send(self, message: str) -> None: ...

    async def recv(self) -> str | bytes: ...


Connect = Callable[[str], AbstractAsyncContextManager[WebSocket]]


class StreamError(Exception):
    """Alpaca sent an error message. `code` follows Alpaca's stream error codes."""

    def __init__(self, code: int, msg: str) -> None:
        super().__init__(f"{code} {msg}")
        self.code = code


AUTH_FAILED = 402
SYMBOL_LIMIT = 405
CONNECTION_LIMIT = 406
# Errors that retrying soon won't fix: bad request, not authenticated, bad keys, the plan
# lacks the feed, bad action. Wait long, so the endpoint isn't hammered.
PERSISTENT = frozenset({400, 401, AUTH_FAILED, 409, 410})
HEALTHY_SESSION_S = 60.0  # a session this long resets the backoff


@dataclass
class Backoff:
    """Exponential backoff with jitter; longer fixed waits for errors that won't clear fast."""

    base_s: float = 1.0
    max_s: float = 60.0
    attempt: int = 0
    rand: Callable[[], float] = random.random

    def next_delay(self, error: BaseException | None) -> float:
        if isinstance(error, StreamError) and error.code == CONNECTION_LIMIT:
            # Another connection holds the one allowed slot (e.g. the old container
            # during a deploy). It frees within a minute or so.
            return 60.0
        if isinstance(error, StreamError) and error.code in PERSISTENT:
            return 300.0  # won't clear by itself; the health alarm tells the owner
        delay = min(self.max_s, self.base_s * 2**self.attempt)
        self.attempt += 1
        return delay * (1 + 0.25 * self.rand())

    def reset(self) -> None:
        self.attempt = 0


def subscription_diff(current: set[str], desired: set[str]) -> tuple[list[str], list[str]]:
    """(to subscribe, to unsubscribe), sorted, so changes are explicit and testable."""
    return sorted(desired - current), sorted(current - desired)


def _default_connect(url: str) -> AbstractAsyncContextManager[WebSocket]:
    from websockets.asyncio.client import connect

    return connect(url, open_timeout=15, ping_interval=20, ping_timeout=20, max_size=2**22)


@dataclass
class NewsStream:
    """Keeps one authenticated news socket subscribed to the desired symbols.

    `symbols()` is asked again every `refresh_s` and the subscription follows its answer.
    Each refresh while connected also reports life (`on_alive`), so a quiet socket isn't
    mistaken for a dead one.
    """

    creds: Credentials
    symbols: Callable[[], Awaitable[list[str]]]
    on_items: Callable[[list[dict[str, Any]]], Awaitable[None]]
    on_alive: Callable[[], Awaitable[None]]
    on_error: Callable[[str], Awaitable[None]]
    url: str = NEWS_STREAM_URL
    connect: Connect = _default_connect
    refresh_s: float = 120.0
    tick_s: float = 5.0
    backoff: Backoff = field(default_factory=Backoff)
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    subscribed: set[str] = field(default_factory=set)
    authed_at: float | None = None

    async def run(self, stop: asyncio.Event) -> None:
        loop = asyncio.get_running_loop()
        while not stop.is_set():
            error: BaseException | None = None
            self.authed_at = None
            try:
                async with self.connect(self.url) as ws:
                    await self._session(ws, stop)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # network errors, closed sockets, Alpaca errors
                error = exc
                log.warning("news stream disconnected: %s", _describe(exc))
                await self.on_error(_describe(exc))
            self.subscribed = set()
            if stop.is_set():
                break
            # Only a session that stayed up a while proves the problem is gone; resetting
            # at login would retry every second when an error follows each subscribe.
            if self.authed_at is not None and loop.time() - self.authed_at >= HEALTHY_SESSION_S:
                self.backoff.reset()
            delay = self.backoff.next_delay(error)
            log.info("news stream reconnecting in %.0fs", delay)
            await _sleep_or_stop(self.sleep, delay, stop)

    async def _session(self, ws: WebSocket, stop: asyncio.Event) -> None:
        await self._expect(ws, "connected")
        await ws.send(json.dumps(self.creds.auth_message()))
        await self._expect(ws, "authenticated")
        log.info("news stream authenticated")
        loop = asyncio.get_running_loop()
        self.authed_at = loop.time()
        next_refresh = 0.0
        while not stop.is_set():
            if loop.time() >= next_refresh:
                await self._resubscribe(ws)
                await self.on_alive()
                next_refresh = loop.time() + self.refresh_s
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=self.tick_s)
            except TimeoutError:
                continue
            await self._handle(_messages(raw))

    async def _resubscribe(self, ws: WebSocket) -> None:
        desired = set(await self.symbols())
        add, remove = subscription_diff(self.subscribed, desired)
        if add:
            await ws.send(json.dumps({"action": "subscribe", "news": add}))
        if remove:
            await ws.send(json.dumps({"action": "unsubscribe", "news": remove}))
        if add or remove:
            log.info("news stream: +%d -%d symbols (now %d)", len(add), len(remove), len(desired))
            # Confirmed by the server's "subscription" message; assume success meanwhile.
            self.subscribed = desired

    async def _handle(self, messages: list[dict[str, Any]]) -> None:
        news = [m for m in messages if m.get("T") == "n"]
        for m in messages:
            kind = m.get("T")
            if kind == "subscription":
                self.subscribed = {str(s) for s in m.get("news") or []}
            elif kind == "error":
                code, msg = int(m.get("code", 0)), str(m.get("msg", ""))
                if code == SYMBOL_LIMIT:
                    # Keep the connection; the setting asks for more than the plan allows.
                    log.error("news stream: symbol limit reached (%s)", msg)
                    await self.on_error(f"{code} {msg}")
                else:
                    raise StreamError(code, msg)
        if news:
            await self.on_items(news)

    async def _expect(self, ws: WebSocket, what: str) -> None:
        for m in _messages(await asyncio.wait_for(ws.recv(), timeout=15)):
            if m.get("T") == "error":
                raise StreamError(int(m.get("code", 0)), str(m.get("msg", "")))
            if m.get("T") == "success" and m.get("msg") == what:
                return
        raise StreamError(0, f"expected {what!r}")


def _messages(raw: str | bytes) -> list[dict[str, Any]]:
    data = json.loads(raw)
    items = data if isinstance(data, list) else [data]
    return [m for m in items if isinstance(m, dict)]


def _describe(exc: BaseException) -> str:
    return str(exc) if isinstance(exc, StreamError) else type(exc).__name__


async def _sleep_or_stop(
    sleep: Callable[[float], Awaitable[None]], delay: float, stop: asyncio.Event
) -> None:
    sleeper = asyncio.ensure_future(sleep(delay))
    stopper = asyncio.ensure_future(stop.wait())
    await asyncio.wait({sleeper, stopper}, return_when=asyncio.FIRST_COMPLETED)
    for task in (sleeper, stopper):
        task.cancel()


# --- the adapter (SourceAdapter protocol) ------------------------------------------------


class AlpacaNews:
    """SourceAdapter for Alpaca news. `fetch` is the poll; the socket is `NewsStream`."""

    name = SOURCE
    mode: Literal["stream", "poll", "batch"] = "stream"
    expected_heartbeat: HeartbeatRule = SOURCE_RULES[SOURCE]

    def __init__(self, client: AlpacaClient, symbols: Callable[[], Awaitable[list[str]]]):
        self._client = client
        self._symbols = symbols

    async def fetch(self, since: datetime | None) -> AsyncIterator[RawItem]:
        now = datetime.now(UTC)
        symbols = await self._symbols()
        if not symbols:
            return
        payloads = await self._client.news(symbols, since or now - timedelta(hours=1))
        for p in payloads:
            if p.get("id") is not None:
                item_id = str(p["id"])
                yield RawItem(source=SOURCE, source_item_id=item_id, payload=p, received_at=now)

    def stream(self) -> AsyncIterator[RawItem]:
        raise NotImplementedError("the live socket runs as NewsStream (callbacks report health)")

    def normalize(self, item: RawItem) -> list[NormalizedEvent]:
        return normalize_news(item)
