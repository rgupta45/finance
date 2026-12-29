"""Watch lists are private per user; the auto watch list sees every listing, as ids only."""

import secrets
import string
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from finance.core.db import UserScope, scoped_session, shared_session
from tests.isolation.conftest import create_user

pytestmark = pytest.mark.integration


async def _listing(rw: AsyncEngine) -> UUID:
    ticker = "W" + "".join(secrets.choice(string.ascii_uppercase) for _ in range(4))
    async with shared_session(rw) as s:
        cid = (
            await s.execute(
                text("INSERT INTO ref.company (name) VALUES (:n) RETURNING company_id"),
                {"n": f"Watch test {ticker}"},
            )
        ).scalar_one()
        lid = (
            await s.execute(
                text(
                    "INSERT INTO ref.listing (company_id, ticker, exchange, currency, valid_from)"
                    " VALUES (:c, :t, 'XNYS', 'USD', '2000-01-01') RETURNING listing_id"
                ),
                {"c": cid, "t": ticker},
            )
        ).scalar_one()
    return UUID(str(lid))


async def _watch(rw: AsyncEngine, user: UUID, listing: UUID) -> None:
    async with scoped_session(UserScope(user, "self"), rw) as s:
        await s.execute(
            text("INSERT INTO portfolio.watchlist (user_id, listing_id) VALUES (:u, :l)"),
            {"u": user, "l": listing},
        )


async def _visible(rw: AsyncEngine, user: UUID) -> set[UUID]:
    async with scoped_session(UserScope(user, "self"), rw) as s:
        rows = await s.execute(text("SELECT listing_id FROM portfolio.watchlist"))
        return {r.listing_id for r in rows}


async def test_each_user_sees_only_their_watch_list(rw: AsyncEngine) -> None:
    a, b = await create_user(rw), await create_user(rw)
    la, lb = await _listing(rw), await _listing(rw)
    await _watch(rw, a, la)
    await _watch(rw, b, lb)
    assert await _visible(rw, a) == {la}
    assert await _visible(rw, b) == {lb}
    async with shared_session(rw) as s:
        assert (await s.execute(text("SELECT count(*) FROM portfolio.watchlist"))).scalar() == 0


async def test_a_user_cannot_add_to_someone_elses_list(rw: AsyncEngine) -> None:
    a, b = await create_user(rw), await create_user(rw)
    listing = await _listing(rw)
    with pytest.raises(Exception, match="row-level security"):
        async with scoped_session(UserScope(a, "self"), rw) as s:
            await s.execute(
                text("INSERT INTO portfolio.watchlist (user_id, listing_id) VALUES (:u, :l)"),
                {"u": b, "l": listing},
            )


async def test_auto_watchlist_unions_all_users_without_owners(rw: AsyncEngine) -> None:
    a, b = await create_user(rw), await create_user(rw)
    shared, only_b = await _listing(rw), await _listing(rw)
    await _watch(rw, a, shared)
    await _watch(rw, b, shared)
    await _watch(rw, b, only_b)
    async with shared_session(rw) as s:
        result = await s.execute(text("SELECT * FROM market.auto_watchlist()"))
        assert list(result.keys()) == ["listing_id"]  # ids only: no user is revealed
        ids = [r.listing_id for r in result]
    assert {shared, only_b} <= set(ids)
    assert ids.count(shared) == 1
