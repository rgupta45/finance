"""Finnhub earnings, press wires and first-reporter stats against real Postgres (D-144)."""

import asyncio
import secrets
import string
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from finance.core.db import UserScope, scoped_session, shared_session
from finance.ingest.adapters.finnhub import FinnhubClient
from finance.ingest.adapters.press import FeedReader
from finance.ingest.base import EventKind, NormalizedEvent
from finance.ingest.normalize import extract_numbers
from finance.ingest.pipeline import IngestPipeline
from finance.ingest.polls import NewsPolls
from finance.ingest.stats import first_reporter
from tests.isolation.conftest import create_user

pytestmark = pytest.mark.integration


def _ticker() -> str:
    return "F" + "".join(secrets.choice(string.ascii_uppercase) for _ in range(4))


async def _watched(rw: AsyncEngine, ticker: str) -> tuple[UUID, UUID]:
    async with shared_session(rw) as s:
        cid = (
            await s.execute(
                text("INSERT INTO ref.company (name) VALUES (:n) RETURNING company_id"),
                {"n": f"Finnhub test {ticker}"},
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


async def test_earnings_calendar_is_point_in_time(rw: AsyncEngine) -> None:
    ticker = _ticker()
    _, listing = await _watched(rw, ticker)
    entry: dict[str, Any] = {
        "symbol": ticker, "date": "2027-01-26", "hour": "amc", "quarter": 4, "year": 2026,
        "epsEstimate": 1.234567891, "revenueEstimate": 1.2345e9, "epsActual": None,
        "revenueActual": None,
    }  # fmt: skip

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"earningsCalendar": [entry]})

    client = FinnhubClient(SecretStr("fake"), transport=httpx.MockTransport(handler))
    polls = NewsPolls(rw, IngestPipeline(rw), asyncio.Lock(), finnhub=client, feeds=None)
    assert await polls.earnings_once() >= 1
    assert await polls.earnings_once() == 0  # unchanged (after rounding): no new row
    entry.update(epsActual=1.31, revenueActual=1.3e9)  # the release
    assert await polls.earnings_once() >= 1
    async with shared_session(rw) as s:
        rows = (
            await s.execute(
                text(
                    "SELECT eps_estimate, eps_actual, report_hour FROM market.earnings_calendar "
                    "WHERE listing_id = :l ORDER BY known_at"
                ),
                {"l": listing},
            )
        ).all()
    assert [(str(r.eps_estimate), r.eps_actual is None, r.report_hour) for r in rows] == [
        ("1.234568", True, "amc"),
        ("1.234568", False, "amc"),
    ]
    await client.aclose()


STORY = (
    "{t} Corp said on Tuesday it agreed to buy a sensor maker for $410 million in cash, "
    "expanding its industrial automation business and adding about 600 engineers"
)


def _event(source: str, ticker: str, at: datetime, extra: str = "") -> NormalizedEvent:
    body = STORY.format(t=ticker) + extra
    return NormalizedEvent(
        source=source,
        source_item_id=uuid.uuid4().hex,
        kind=EventKind.PRESS_RELEASE if source.startswith("press") else EventKind.NEWS,
        published_at=at,
        received_at=at,
        title=f"{ticker} to buy sensor maker",
        body=body,
        numbers=extract_numbers(body),
        tickers=[ticker],
        raw={},
    )


async def test_one_story_from_three_sources_is_one_cluster_and_counts_first(
    rw: AsyncEngine,
) -> None:
    ticker = _ticker()
    await _watched(rw, ticker)
    tag = uuid.uuid4().hex[:6]
    wire, fin, alp = f"press_t{tag}", f"finnhub_t{tag}", f"alpaca_t{tag}"
    t0 = datetime.now(UTC) - timedelta(minutes=30)
    pipe = IngestPipeline(rw)  # one shared index, as in the stream process
    (a,) = await pipe.ingest(wire, [_event(wire, ticker, t0)])
    (b,) = await pipe.ingest(fin, [_event(fin, ticker, t0 + timedelta(seconds=90))])
    (c,) = await pipe.ingest(
        alp, [_event(alp, ticker, t0 + timedelta(minutes=5), ", the company said")]
    )
    assert a.cluster_id == b.cluster_id == c.cluster_id
    async with shared_session(rw) as s:
        stats = {
            x.source: x
            for x in await first_reporter(s, t0 - timedelta(seconds=1), t0 + timedelta(hours=1))
        }
    assert (stats[wire].first, stats[wire].shared, stats[wire].median_lag_s) == (1, 1, None)
    assert (stats[fin].first, stats[fin].median_lag_s) == (0, 90.0)
    assert (stats[alp].first, stats[alp].median_lag_s) == (0, 300.0)
    assert stats[wire].first_share == 1.0


async def test_press_poll_stores_and_links_a_release(rw: AsyncEngine) -> None:
    ticker = _ticker()
    company, _ = await _watched(rw, ticker)
    guid = uuid.uuid4().hex
    pub = (datetime.now(UTC) - timedelta(minutes=2)).strftime("%a, %d %b %Y %H:%M:%S GMT")
    feed = f"""<?xml version="1.0"?><rss version="2.0"><channel><item>
      <guid isPermaLink="false">{guid}</guid>
      <link>https://wire.test/{guid}</link>
      <title>{ticker} Corp announces a new plant</title>
      <description>&lt;p&gt;{ticker} Corp (NASDAQ: {ticker}) opens a plant.&lt;/p&gt;</description>
      <pubDate>{pub}</pubDate></item></channel></rss>""".encode()
    reader = FeedReader(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=feed)))
    polls = NewsPolls(rw, IngestPipeline(rw), asyncio.Lock(), finnhub=None, feeds=reader)
    assert await polls.press_once() >= 1  # each default wire answers with the same feed
    async with shared_session(rw) as s:
        rows = (
            await s.execute(
                text(
                    "SELECT e.kind::text AS kind, ec.company_id, ec.method, ec.status "
                    "FROM events.event e JOIN events.event_company ec USING (event_id) "
                    "WHERE e.source_item_id = :g"
                ),
                {"g": guid},
            )
        ).all()
        health = (
            await s.execute(
                text("SELECT status FROM events.source_health WHERE source = 'press_prnewswire'")
            )
        ).scalar()
    assert rows and all(
        (r.kind, r.company_id, r.method, r.status) == ("press_release", company, "ticker", "linked")
        for r in rows
    )
    assert health is not None
    await reader.aclose()
