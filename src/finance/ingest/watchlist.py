"""The auto watch list as tickers, and which of them get the live stream (D-022, D-108).

`market.auto_watchlist()` returns the listings anyone watches, as ids only: no counts and no
owners (D-140), so ranking can't use "how many people watch it". Until holdings arrive in
milestone 1b (largest holdings first, D-108), streams take the first tickers in
alphabetical order. The ranking is a plain function so 1b can replace it.
"""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)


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
    """Current US listings on anyone's watch list.

    A watch-list row can point at a listing the SEC refresh has since closed (a ticker or
    exchange change). It then maps to its company's current listing: the same one if it's
    still current, else the company's first current listing by exchange and ticker. A
    company with no current listing (delisted) is skipped, with a log line.
    """
    rows = await session.execute(
        text(
            "SELECT w.listing_id AS watched_id, l.ticker AS watched_ticker, "
            "c.ticker, c.exchange, c.listing_id "
            "FROM market.auto_watchlist() AS w "
            "JOIN ref.listing l ON l.listing_id = w.listing_id "
            "LEFT JOIN LATERAL ("
            "  SELECT x.ticker, x.exchange, x.listing_id FROM ref.listing x "
            "  WHERE x.company_id = l.company_id AND x.valid_to IS NULL AND x.known_to IS NULL "
            "  ORDER BY (x.listing_id = l.listing_id) DESC, x.exchange, x.ticker LIMIT 1"
            ") AS c ON true"
        )
    )
    out: dict[UUID, WatchedListing] = {}
    for r in rows:
        if r.listing_id is None:
            log.info(
                "watched listing %s (%s) has no current listing: skipped",
                r.watched_id,
                r.watched_ticker,
            )
            continue
        out.setdefault(r.listing_id, WatchedListing(r.ticker, r.exchange, r.listing_id))
    return sorted(out.values())
