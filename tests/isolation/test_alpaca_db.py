"""Alpaca poll and daily bars against real Postgres as app_rw, with a fake Alpaca."""

import secrets
import string
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from finance.core.db import UserScope, scoped_session, shared_session
from finance.ingest.adapters import alpaca_bars as bars
from finance.ingest.adapters.alpaca import AlpacaClient, Credentials
from finance.ingest.adapters.alpaca_news import SOURCE
from finance.ingest.stream import StreamService
from tests.isolation.conftest import create_user

pytestmark = pytest.mark.integration

CREDS = Credentials(SecretStr("fake-key-id"), SecretStr("fake-secret-value"))


def _ticker() -> str:
    return "Q" + "".join(secrets.choice(string.ascii_uppercase) for _ in range(4))


async def _watched_listing(rw: AsyncEngine, ticker: str) -> tuple[UUID, UUID]:
    async with shared_session(rw) as s:
        cid = (
            await s.execute(
                text("INSERT INTO ref.company (name) VALUES (:n) RETURNING company_id"),
                {"n": f"Alpaca test {ticker}"},
            )
        ).scalar_one()
        lid = (
            await s.execute(
                text(
                    "INSERT INTO ref.listing (company_id, ticker, exchange, currency, valid_from)"
                    " VALUES (:c, :t, 'XNAS', 'USD', '2000-01-01') RETURNING listing_id"
                ),
                {"c": cid, "t": ticker},
            )
        ).scalar_one()
    user = await create_user(rw)
    async with scoped_session(UserScope(user), rw) as s:
        await s.execute(
            text("INSERT INTO portfolio.watchlist (user_id, listing_id) VALUES (:u, :l)"),
            {"u": user, "l": lid},
        )
    return UUID(str(cid)), UUID(str(lid))


def _news(item_id: int, ticker: str, minutes_ago: int) -> dict[str, Any]:
    when = datetime.now(UTC) - timedelta(minutes=minutes_ago)
    return {
        "id": item_id,
        "headline": f"{ticker} agrees a {item_id % 97} million dollar supply deal with a partner",
        "summary": f"The company said the agreement, worth ${item_id % 97} million, runs for "
        "three years and covers its main product lines in North America and Europe.",
        "created_at": when.isoformat().replace("+00:00", "Z"),
        "url": f"https://example.com/news/{item_id}",
        "symbols": [ticker],
        "source": "benzinga",
    }


class FakeAlpaca:
    def __init__(self, news: list[dict[str, Any]], bars_by_symbol: dict[str, Any]) -> None:
        self.news = news
        self.bars = bars_by_symbol
        self.calls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request.url.path)
        if request.url.path == "/v1beta1/news":
            asked = set(request.url.params["symbols"].split(","))
            hits = [n for n in self.news if asked & set(n["symbols"])]
            return httpx.Response(200, json={"news": hits, "next_page_token": None})
        asked = set(request.url.params["symbols"].split(","))
        found = {k: v for k, v in self.bars.items() if k in asked}
        return httpx.Response(200, json={"bars": found, "next_page_token": None})


def _service(rw: AsyncEngine, fake: FakeAlpaca) -> StreamService:
    client = AlpacaClient(CREDS, transport=httpx.MockTransport(fake))
    return StreamService(rw, client, CREDS)


async def test_poll_stores_links_and_is_idempotent(rw: AsyncEngine) -> None:
    ticker = _ticker()
    company, _ = await _watched_listing(rw, ticker)
    base = secrets.randbelow(10**9) + 10**9
    fake = FakeAlpaca([_news(base + 1, ticker, 3), _news(base + 2, ticker, 2)], {})
    svc = _service(rw, fake)
    await svc.resume_cursor()

    assert await svc.poll_once() == 2
    # The next poll sees the same items (overlap): nothing new is stored.
    assert await svc.poll_once() == 0
    # A fresh process (empty memory) re-reads them: the database keeps one copy.
    assert await _service(rw, fake).poll_once() == 2

    async with shared_session(rw) as s:
        rows = (
            await s.execute(
                text(
                    "SELECT e.source_item_id, ec.company_id, ec.method, ec.status "
                    "FROM events.event e JOIN events.event_company ec USING (event_id) "
                    "WHERE e.source = :s AND e.source_item_id = ANY(:ids) ORDER BY 1"
                ),
                {"s": SOURCE, "ids": [str(base + 1), str(base + 2)]},
            )
        ).all()
        assert [tuple(r) for r in rows] == [
            (str(base + 1), company, "ticker", "linked"),
            (str(base + 2), company, "ticker", "linked"),
        ]
        health = (
            await s.execute(
                text("SELECT status, last_item_at FROM events.source_health WHERE source = :s"),
                {"s": SOURCE},
            )
        ).one()
        assert health.status == "ok"
        assert datetime.now(UTC) - health.last_item_at < timedelta(minutes=1)


async def test_daily_bars_upsert_once_per_session(rw: AsyncEngine) -> None:
    ticker = _ticker()
    _, listing = await _watched_listing(rw, ticker)
    fake = FakeAlpaca(
        [],
        {
            ticker: [
                {"t": "2026-12-28T05:00:00Z", "o": 10, "h": 11, "l": 9.5, "c": 10.5, "v": 1000},
                {"t": "2026-12-29T05:00:00Z", "o": 10.5, "h": 12, "l": 10, "c": 11.75, "v": 2000},
            ]
        },
    )
    svc = _service(rw, fake)
    after_close = datetime(2026, 12, 29, 23, 30, tzinfo=UTC)  # 18:30 New York
    assert await svc.bars_once(after_close) >= 2
    fetches = fake.calls.count("/v2/stocks/bars")  # >1 when the shared DB watches >50 stocks
    assert fetches >= 1
    assert await svc.bars_once(after_close) == 0  # same session: no second fetch
    assert fake.calls.count("/v2/stocks/bars") == fetches

    async with shared_session(rw) as s:
        rows = (
            await s.execute(
                text(
                    "SELECT d, open, high, low, close, volume, known_at FROM market.price_daily "
                    "WHERE listing_id = :l ORDER BY d"
                ),
                {"l": listing},
            )
        ).all()
    assert [(r.d, float(r.close), r.volume) for r in rows] == [
        (date(2026, 12, 28), 10.5, 1000),
        (date(2026, 12, 29), 11.75, 2000),
    ]
    last = rows[1]
    stored = bars.DailyBar(listing, last.d, last.open, last.high, last.low, last.close, last.volume)

    async def known_at() -> Any:
        async with shared_session(rw) as s:
            return (
                await s.execute(
                    text(
                        "SELECT close, known_at FROM market.price_daily "
                        "WHERE listing_id = :l AND d = :d"
                    ),
                    {"l": listing, "d": last.d},
                )
            ).one()

    # The same values again leave the row untouched...
    async with shared_session(rw) as s:
        await bars.upsert_bars(s, [stored])
    assert (await known_at()).known_at == last.known_at
    # ...a corrected close updates it.
    async with shared_session(rw) as s:
        await bars.upsert_bars(s, [replace(stored, close=Decimal("11.80"))])
    fixed = await known_at()
    assert fixed.close == Decimal("11.80") and fixed.known_at > last.known_at


async def test_closed_listings_map_to_the_current_one(rw: AsyncEngine) -> None:
    from finance.ingest.watchlist import watched_listings

    old_ticker, new_ticker, gone_ticker = _ticker(), _ticker(), _ticker()
    company, old_listing = await _watched_listing(rw, old_ticker)
    _, gone_listing = await _watched_listing(rw, gone_ticker)
    async with shared_session(rw) as s:
        # The ticker changed: the old listing is closed and a new one opened.
        await s.execute(
            text("UPDATE ref.listing SET valid_to = '2026-12-01' WHERE listing_id = ANY(:ids)"),
            {"ids": [old_listing, gone_listing]},
        )
        new_listing = (
            await s.execute(
                text(
                    "INSERT INTO ref.listing (company_id, ticker, exchange, currency, valid_from)"
                    " VALUES (:c, :t, 'XNAS', 'USD', '2026-12-01') RETURNING listing_id"
                ),
                {"c": company, "t": new_ticker},
            )
        ).scalar_one()
        watched = await watched_listings(s)
    tickers = {w.ticker: w.listing_id for w in watched}
    assert tickers.get(new_ticker) == new_listing  # followed to the current listing
    assert old_ticker not in tickers
    assert gone_ticker not in tickers  # delisted: skipped
