"""The auto watch list as tickers, and which of them get the live stream (D-022, D-108).

`market.auto_watchlist()` returns the listings anyone watches, as ids only: no counts and no
owners (D-140), so ranking can't use "how many people watch it". Until holdings arrive in
milestone 1b (largest holdings first, D-108), streams take the first tickers in
alphabetical order. The ranking is a plain function so 1b can replace it.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True, order=True)
class WatchedListing:
    ticker: str
    exchange: str
    listing_id: UUID


Ranker = Callable[[Sequence[WatchedListing]], list[WatchedListing]]


def rank_by_ticker(listings: Sequence[WatchedListing]) -> list[WatchedListing]:
    """Default ranking: alphabetical by ticker (deterministic, so restarts pick the same)."""
    return sorted(listings)


def split_for_stream(
    listings: Sequence[WatchedListing], cap: int, ranker: Ranker = rank_by_ticker
) -> tuple[list[WatchedListing], list[WatchedListing]]:
    """The `cap` highest-ranked listings for the live stream, and the rest."""
    ranked = ranker(listings)
    cap = max(cap, 0)
    return ranked[:cap], ranked[cap:]


async def watched_listings(session: AsyncSession) -> list[WatchedListing]:
    """Current US listings on anyone's watch list."""
    rows = await session.execute(
        text(
            "SELECT l.ticker, l.exchange, l.listing_id "
            "FROM market.auto_watchlist() AS w JOIN ref.listing l USING (listing_id) "
            "WHERE l.valid_to IS NULL AND l.known_to IS NULL"
        )
    )
    return [WatchedListing(r.ticker, r.exchange, r.listing_id) for r in rows]
