"""A user's watch list (D-022), edited in that user's own scope (row-level security).

`add_funds` runs first from the CLI: a ticker that isn't in the company master is looked up
as an ETF and added to it (D-147), so `add` then finds it.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from finance.core.db import UserScope, scoped_session, shared_session
from finance.ingest import funds
from finance.ingest.adapters.sec_tickers import normalize_ticker


class WatchError(ValueError):
    pass


@dataclass(frozen=True)
class Watched:
    ticker: str
    exchange: str
    company: str
    added_at: datetime
    closed: bool  # the listing ended (delisted, moved exchange, ticker reassigned)


async def _resolve(s: AsyncSession, ticker: str, exchange: str | None) -> UUID:
    t = normalize_ticker(ticker)
    rows = (
        await s.execute(
            text(
                "SELECT listing_id, exchange FROM ref.listing WHERE ticker = :t "
                "AND (CAST(:x AS text) IS NULL OR exchange = :x) "
                "AND valid_to IS NULL AND known_to IS NULL ORDER BY exchange"
            ),
            {"t": t, "x": exchange},
        )
    ).all()
    if not rows:
        raise WatchError(f"unknown ticker {t}" + (f" on {exchange}" if exchange else ""))
    if len(rows) > 1:
        options = ", ".join(r.exchange for r in rows)
        raise WatchError(f"{t} trades on several exchanges ({options}); pass --exchange")
    return UUID(str(rows[0].listing_id))


async def _needs_lookup(s: AsyncSession, ticker: str, exchange: str | None) -> bool:
    """True for a ticker with no current listing, or an ETF asked for on a new exchange.

    A ticker a company (not a fund) lists is never looked up as a fund, whatever exchange
    was asked for: `add` then resolves it, or says it isn't on that exchange.
    """
    rows = (
        await s.execute(
            text(
                "SELECT l.exchange, EXISTS (SELECT 1 FROM ref.identifier i "
                "  WHERE i.company_id = l.company_id AND i.scheme = :s "
                "  AND i.valid_to IS NULL AND i.known_to IS NULL) AS is_fund "
                "FROM ref.listing l WHERE l.ticker = :t "
                "AND l.valid_to IS NULL AND l.known_to IS NULL"
            ),
            {"t": ticker, "s": funds.SERIES_SCHEME},
        )
    ).all()
    if not rows:
        return True
    if exchange is None or any(not r.is_fund for r in rows):
        return False
    return all(r.exchange != exchange for r in rows)


async def add_funds(
    tickers: Sequence[str],
    exchange: str | None,
    find_fund: funds.FundFinder,
    engine: AsyncEngine | None = None,
) -> list[str]:
    """Add unknown tickers to the company master as ETFs. Returns the tickers added.

    Every lookup happens before anything is written, so one ticker that is neither a
    company nor an ETF adds nothing.
    """
    async with shared_session(engine) as s:
        unknown = [
            t
            for t in dict.fromkeys(normalize_ticker(x) for x in tickers)
            if await _needs_lookup(s, t, exchange)
        ]
    found: list[funds.FundInfo] = []
    for ticker in unknown:
        try:
            found.append(await find_fund(ticker))
        except funds.FundNotFound as exc:
            raise WatchError(str(exc)) from None
    if not found:
        return []
    added: list[str] = []
    try:
        async with shared_session(engine) as s:
            for info in found:
                _, created = await funds.apply_fund(
                    s, info, exchange or funds.DEFAULT_EXCHANGE, datetime.now(UTC).date()
                )
                if created:
                    added.append(info.fund.ticker)
    except funds.FundNotFound as exc:
        raise WatchError(str(exc)) from None
    return added


async def add(
    user: UUID,
    tickers: list[str],
    exchange: str | None = None,
    engine: AsyncEngine | None = None,
) -> int:
    """Add tickers; returns how many were new. All or nothing."""
    added = 0
    try:
        async with scoped_session(UserScope(user), engine) as s:
            for ticker in tickers:
                listing = await _resolve(s, ticker, exchange)
                result = await s.execute(
                    text(
                        "INSERT INTO portfolio.watchlist (user_id, listing_id) VALUES (:u, :l) "
                        "ON CONFLICT DO NOTHING"
                    ),
                    {"u": user, "l": listing},
                )
                added += result.rowcount  # type: ignore[attr-defined]
    except IntegrityError as exc:
        if "app_user" in str(exc.orig):
            raise WatchError("no such user") from None
        raise
    return added


async def remove(
    user: UUID, tickers: list[str], exchange: str | None = None, engine: AsyncEngine | None = None
) -> int:
    """Remove the user's entries for these tickers, current or closed listings alike."""
    removed = 0
    async with scoped_session(UserScope(user), engine) as s:
        for ticker in tickers:
            result = await s.execute(
                text(
                    "DELETE FROM portfolio.watchlist w USING ref.listing l "
                    "WHERE w.listing_id = l.listing_id AND w.user_id = :u AND l.ticker = :t "
                    "AND (CAST(:x AS text) IS NULL OR l.exchange = :x)"
                ),
                {"u": user, "t": normalize_ticker(ticker), "x": exchange},
            )
            removed += result.rowcount  # type: ignore[attr-defined]
    return removed


async def listing(user: UUID, engine: AsyncEngine | None = None) -> list[Watched]:
    async with scoped_session(UserScope(user), engine) as s:
        rows = await s.execute(
            text(
                "SELECT l.ticker, l.exchange, c.name, w.added_at, "
                "(l.valid_to IS NOT NULL OR l.known_to IS NOT NULL) AS closed "
                "FROM portfolio.watchlist w "
                "JOIN ref.listing l ON l.listing_id = w.listing_id "
                "JOIN ref.company c ON c.company_id = l.company_id ORDER BY l.ticker"
            )
        )
        return [Watched(r.ticker, r.exchange, r.name, r.added_at, r.closed) for r in rows]
