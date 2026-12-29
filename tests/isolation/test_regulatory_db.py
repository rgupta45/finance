"""EDGAR and halts polls against real Postgres: watched only, linked, idempotent, unmerged."""

import asyncio
import secrets
import string
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from finance.core.db import UserScope, scoped_session, shared_session
from finance.ingest.adapters import halts
from finance.ingest.pipeline import IngestPipeline
from finance.jobs import regulatory as reg
from tests.isolation.conftest import create_user
from tests.unit.test_edgar_latest import _entry
from tests.unit.test_edgar_latest import _feed as atom
from tests.unit.test_halts import _feed as rss
from tests.unit.test_halts import _item

pytestmark = pytest.mark.integration

WEEKDAY_11AM = datetime(2026, 12, 29, 16, 0, tzinfo=UTC)  # due for both polls


def _ticker() -> str:
    return "Q" + "".join(secrets.choice(string.ascii_uppercase) for _ in range(4))


def _cik() -> str:
    return f"{secrets.randbelow(10**9) + 9 * 10**9:010d}"  # 10 digits, unlikely to exist


def _accession() -> str:
    return f"{secrets.randbelow(10**10):010d}-26-{secrets.randbelow(10**6):06d}"


async def _watched_company(rw: AsyncEngine, ticker: str, cik: str) -> UUID:
    async with shared_session(rw) as s:
        cid = (
            await s.execute(
                text("INSERT INTO ref.company (name) VALUES (:n) RETURNING company_id"),
                {"n": f"Reg test {ticker}"},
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
        await s.execute(
            text(
                "INSERT INTO ref.identifier (company_id, scheme, value, valid_from) "
                "VALUES (:c, 'cik', :v, '2000-01-01')"
            ),
            {"c": cid, "v": cik},
        )
    user = await create_user(rw)
    async with scoped_session(UserScope(user), rw) as s:
        await s.execute(
            text("INSERT INTO portfolio.watchlist (user_id, listing_id) VALUES (:u, :l)"),
            {"u": user, "l": lid},
        )
    return UUID(str(cid))


def _runtime(rw: AsyncEngine) -> reg.Runtime:
    return reg.Runtime(rw, IngestPipeline(rw), asyncio.Lock())


def _iso(ts: datetime) -> str:
    return ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S+00:00")


async def test_edgar_poll_stores_watched_filings_linked_by_cik(rw: AsyncEngine) -> None:
    ticker, cik = _ticker(), _cik()
    company = await _watched_company(rw, ticker, cik)
    eight_k, form4, unrelated = _accession(), _accession(), _accession()
    at = _iso(datetime.now(UTC) - timedelta(minutes=2))
    feed = atom(
        _entry("8-K", f"Reg test {ticker} Inc.", cik, "Filer", eight_k, at, ["Item 8.01: Other"]),
        _entry("4", "Doe Jane", _cik(), "Reporting", form4, at),
        _entry("4", f"Reg test {ticker} Inc.", cik, "Issuer", form4, at),
        _entry("8-K", "Someone Else Corp", _cik(), "Filer", unrelated, at),
    )

    async def fetch(url: str) -> bytes:
        return feed if "start=0&" in url else atom()

    rt = _runtime(rw)
    result = await reg.poll_edgar(WEEKDAY_11AM, rt=rt, fetch=fetch)
    assert result is not None and result.stored == 2 and not result.failed
    # A restarted process remembers what was stored lately: it passes nothing through again.
    again = await reg.poll_edgar(WEEKDAY_11AM, rt=_runtime(rw), fetch=fetch)
    # Only the unwatched filing (never stored) is new to it.
    assert again is not None and (again.fetched, again.stored) == (1, 0)

    async with shared_session(rw) as s:
        rows = (
            await s.execute(
                text(
                    "SELECT e.source_item_id, e.kind::text AS kind, ec.method, ec.status, "
                    "ec.company_id FROM events.event e "
                    "JOIN events.event_company ec USING (event_id) "
                    "WHERE e.source = 'sec_edgar' AND e.source_item_id = ANY(:ids)"
                ),
                {"ids": [eight_k, form4, unrelated]},
            )
        ).all()
        assert sorted(r.source_item_id for r in rows) == sorted([eight_k, form4])
        assert {(r.kind, r.method, r.status, r.company_id) for r in rows} == {
            ("filing", "cik", "linked", company)
        }
        clusters = await s.execute(
            text(
                "SELECT count(DISTINCT cluster_id) FROM events.event "
                "WHERE source = 'sec_edgar' AND source_item_id = ANY(:ids)"
            ),
            {"ids": [eight_k, form4]},
        )
        assert clusters.scalar_one() == 2  # two filings never merge
        alive = await s.execute(
            text("SELECT last_item_at FROM events.source_health WHERE source = 'sec_edgar'")
        )
        last = alive.scalar_one()
        assert last is not None and datetime.now(UTC) - last < timedelta(minutes=1)


async def test_not_due_minutes_do_nothing(rw: AsyncEngine) -> None:
    saturday = datetime(2027, 1, 2, 16, 3, tzinfo=UTC)
    assert await reg.poll_edgar(saturday, rt=_runtime(rw)) is None
    assert await reg.poll_halts(saturday, rt=_runtime(rw)) is None


async def test_halts_store_each_halt_and_resumption_separately(rw: AsyncEngine) -> None:
    ticker = _ticker()
    company = await _watched_company(rw, ticker, _cik())
    other = _ticker()  # not watched
    # Yesterday, so the resumption time is always in the past (a future one is withheld).
    day = datetime.now(UTC).astimezone(halts.NEW_YORK) - timedelta(days=1)
    today = day.strftime("%m/%d/%Y")
    feeds = [
        rss(_item(ticker, "LUDP"), _item(other, "T1")),
        rss(
            _item(ticker, "LUDP", resume_trade="10:37:15", resume_date=today),
            _item(ticker, "LUDP", halt_time="10:52:00.000"),  # halted again
        ),
    ]
    feeds = [f.replace(b"12/29/2026", today.encode()) for f in feeds]

    async def fetch() -> bytes:
        return feeds.pop(0)

    rt = _runtime(rw)
    assert await reg.poll_halts(WEEKDAY_11AM, rt=rt, fetch=fetch) == 1
    assert await reg.poll_halts(WEEKDAY_11AM, rt=rt, fetch=fetch) == 2

    async with shared_session(rw) as s:
        rows = (
            await s.execute(
                text(
                    "SELECT e.title, e.cluster_id, ec.company_id, ec.method FROM events.event e "
                    "JOIN events.event_company ec USING (event_id) "
                    "WHERE e.source = 'nasdaq_halts' AND e.source_item_id LIKE :p"
                ),
                {"p": f"{ticker}|%"},
            )
        ).all()
        assert len(rows) == 3
        assert len({r.cluster_id for r in rows}) == 3  # none merged
        assert {(r.company_id, r.method) for r in rows} == {(company, "ticker")}
        assert sum(r.title.startswith("Trading resumed") for r in rows) == 1
        n_other = await s.execute(
            text("SELECT count(*) FROM events.event WHERE source_item_id LIKE :p"),
            {"p": f"{other}|%"},
        )
        assert n_other.scalar_one() == 0
