"""Press-release wires over RSS (C1 "company press-release feeds", D-144).

Each wire is its own source (`press_globenewswire`, ...), so first-reporter statistics can
compare them. The feeds are public RSS meant for syndication; they're read every minute
with conditional requests (If-Modified-Since / If-None-Match), so an unchanged feed costs
the wire almost nothing.

A feed lists only its latest 16-20 releases. A burst bigger than that between two reads
is partly missed; `FeedState` notices when a read shares nothing with the previous one and
logs it. The material releases also reach us through the Alpaca/Benzinga stream and
EDGAR 8-Ks, so a gap here is a delay, rarely a loss.

Every release is stored, not only watched companies': they feed the relationship graph
(C10) and discovery later, and matching links the ones we know. Only US-exchange tickers
from GlobeNewswire's stock tags are kept as stated tickers; the text's "(NASDAQ: X)"
tags are found by the matcher anyway.
"""

import calendar
import html
import logging
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import feedparser
import httpx

from finance.core.settings import REGISTRY, Scope, SettingDef
from finance.ingest.base import EventKind, NormalizedEvent, RawItem
from finance.ingest.loops import SourceError
from finance.ingest.normalize import canonical_ticker, extract_numbers

log = logging.getLogger(__name__)

TIMEOUT_S = 20.0
USER_AGENT = "finance-ingest/1.0 (personal research; RSS reader)"
STALE_AFTER = timedelta(hours=48)  # newest release older than this: the feed is stuck
_TAGS = re.compile(r"<[^>]+>")
# GlobeNewswire stock tags look like "NASDAQ:ABCD", "NYSE:X", "LSE:NBPE".
_US_EXCHANGES = frozenset(
    {"NASDAQ", "NYSE", "NYSE AMERICAN", "NYSEAMERICAN", "AMEX", "NYSE ARCA", "CBOE", "BATS"}
)

_INSTALLATION: frozenset[Scope] = frozenset({"installation"})
FEEDS = REGISTRY.register(
    SettingDef(
        "press.feeds",
        dict[str, str],
        {
            "press_globenewswire": (
                "https://www.globenewswire.com/RssFeed/orgclass/1/feedTitle/"
                "GlobeNewswire%20-%20News%20about%20Public%20Companies"
            ),
            "press_prnewswire": "https://www.prnewswire.com/rss/news-releases-list.rss",
            "press_businesswire": (
                "https://feed.businesswire.com/rss/home/?rss=G1QFDERJXkJeGVtRWA=="
            ),
        },
        _INSTALLATION,
        "Press-release RSS feeds: source name -> URL (D-144). Each name needs a "
        "heartbeat rule in ingest/sources.py.",
    )
)


class FeedError(SourceError):
    pass


def _when(parsed: Any) -> datetime | None:
    if not isinstance(parsed, time.struct_time | tuple) or len(parsed) < 6:
        return None
    try:
        return datetime.fromtimestamp(calendar.timegm(tuple(parsed)), tz=UTC)
    except (OverflowError, ValueError, TypeError):
        return None


def _text(value: Any) -> str:
    return " ".join(html.unescape(_TAGS.sub(" ", str(value or ""))).split())


def _us_tickers(tags: Sequence[str]) -> list[str]:
    out: list[str] = []
    for term in tags:
        exchange, sep, ticker = term.rpartition(":")
        ticker = ticker.strip().upper()
        if sep and exchange.strip().upper() in _US_EXCHANGES and 0 < len(ticker) <= 6:
            out.append(canonical_ticker(ticker))
    return sorted(set(out))


def parse_feed(source: str, content: bytes, received_at: datetime) -> list[RawItem]:
    """A feed document -> one RawItem per release, with a plain-JSON payload. Pure."""
    parsed = feedparser.parse(content)
    if parsed.get("bozo") and not parsed.entries:
        raise FeedError(f"{source}: unreadable feed")
    out: list[RawItem] = []
    for e in parsed.entries:
        item_id = str(e.get("id") or e.get("link") or "").strip()
        if not item_id:
            continue
        published = _when(e.get("published_parsed") or e.get("updated_parsed"))
        payload = {
            "id": item_id,
            "title": str(e.get("title") or ""),
            "summary": str(e.get("summary") or ""),
            "link": str(e.get("link") or ""),
            "published": published.isoformat() if published else None,
            "tags": [str(t.get("term")) for t in e.get("tags") or [] if t.get("term")],
            "companies": [str(c.get("name")) for c in e.get("contributors") or [] if c.get("name")],
        }
        out.append(
            RawItem(source=source, source_item_id=item_id, payload=payload, received_at=received_at)
        )
    if parsed.entries and not out:
        # Entries we can't identify (no id, no link): a format change, not a quiet feed.
        raise FeedError(f"{source}: no readable entries")
    return out


def normalize_press(item: RawItem) -> list[NormalizedEvent]:
    """One release -> one `press_release` event. Pure."""
    p = item.payload
    title = _text(p.get("title")) or None
    body = _text(p.get("summary"))
    if not (title or body):
        return []
    published = None
    if p.get("published"):
        published = datetime.fromisoformat(str(p["published"]))
        if published > item.received_at:
            published = item.received_at
    return [
        NormalizedEvent(
            source=item.source,
            source_item_id=item.source_item_id,
            kind=EventKind.PRESS_RELEASE,
            published_at=published,
            received_at=item.received_at,
            title=title,
            body=body or None,
            url=str(p["link"]) if p.get("link") else None,
            numbers=extract_numbers(f"{title or ''}\n{body}"),
            tickers=_us_tickers(p.get("tags") or []),
            raw=dict(p),
        )
    ]


@dataclass
class FeedState:
    """Per-feed memory: validators for conditional requests and the last read's ids."""

    etag: str | None = None
    last_modified: str | None = None
    last_ids: set[str] = field(default_factory=set)
    newest: datetime | None = None  # newest release seen, so a 304 can still go stale

    def gap_suspected(self, ids: set[str]) -> bool:
        """A full read sharing nothing with the previous one may have skipped releases."""
        return bool(self.last_ids) and bool(ids) and not (ids & self.last_ids)


class FeedReader:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._client = httpx.AsyncClient(
            timeout=TIMEOUT_S,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT},
            transport=transport,
        )
        self.state: dict[str, FeedState] = {}

    async def aclose(self) -> None:
        await self._client.aclose()

    def seed_newest(self, source: str, newest: datetime | None) -> None:
        """Start from the newest stored release, so the stale rule survives a restart."""
        state = self.state.setdefault(source, FeedState())
        if newest is not None and (state.newest is None or newest > state.newest):
            state.newest = newest

    async def read(self, source: str, url: str, now: datetime) -> list[RawItem] | None:
        """The feed's releases, or None when it hasn't changed since the last read."""
        state = self.state.setdefault(source, FeedState())
        headers = {}
        if state.etag:
            headers["If-None-Match"] = state.etag
        if state.last_modified:
            headers["If-Modified-Since"] = state.last_modified
        try:
            response = await self._client.get(url, headers=headers)
        except httpx.HTTPError as exc:
            raise FeedError(f"{source}: {type(exc).__name__}") from None
        if response.status_code == 304:
            # A frozen wire can keep answering 304; judge it by the newest release seen.
            if state.newest is not None and now - state.newest > STALE_AFTER:
                raise FeedError(f"{source}: stale feed (newest release {state.newest})")
            return None
        if response.status_code >= 400 or response.status_code == 202:
            # 202: some wires answer bots with an empty "accepted" page.
            raise FeedError(f"{source}: HTTP {response.status_code}")
        items = parse_feed(source, response.content, now)
        if not items:
            # A valid feed with no items (a narrow category over a holiday) is quiet, like a
            # 304, while its last release is recent. Empty with no release ever seen, or
            # for longer than STALE_AFTER, is a broken feed.
            if state.newest is None:
                raise FeedError(f"{source}: empty feed (no release seen)")
            if now - state.newest > STALE_AFTER:
                raise FeedError(f"{source}: stale feed (newest release {state.newest})")
            state.etag = response.headers.get("etag")
            state.last_modified = response.headers.get("last-modified")
            return []
        ids = {i.source_item_id for i in items}
        if state.gap_suspected(ids):
            log.warning("%s: no overlap with the previous read; releases may be missed", source)
        stamps = [str(i.payload["published"]) for i in items if i.payload["published"]]
        times = [datetime.fromisoformat(t) for t in stamps]
        newest = max(times, default=None)
        if newest is None or now - newest > STALE_AFTER:
            raise FeedError(f"{source}: stale feed (newest release {newest or 'unknown'})")
        state.etag = response.headers.get("etag")
        state.last_modified = response.headers.get("last-modified")
        state.last_ids = ids
        state.newest = newest
        return items
