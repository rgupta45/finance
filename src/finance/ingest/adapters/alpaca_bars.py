"""Daily price bars from Alpaca into market.price_daily (C1, D-142).

Runs inside the stream process, which holds the Alpaca keys. After each trading day's
close (18:00 New York, so late prints settle) it fetches the last few days' bars for every
watched listing and upserts them: re-running is harmless, and a missed day is filled by
the next run. Holidays and weekends are skipped with the NYSE calendar.

Bars are unadjusted (`adj_close` stays NULL): splits and dividends come in as corporate
actions and are applied in C2, so stored prices never change after the fact.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from finance.core.calendar import NEW_YORK, is_trading_day, previous_trading_day
from finance.ingest.adapters.alpaca import alpaca_symbol
from finance.ingest.watchlist import WatchedListing

SOURCE = "alpaca_bars_daily"
RUN_AFTER = time(18, 0)  # New York
LOOKBACK_TRADING_DAYS = 5


@dataclass(frozen=True)
class DailyBar:
    listing_id: UUID
    d: date
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal | None
    volume: int | None


def _dec(value: Any) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def parse_bars(
    by_symbol: dict[str, list[dict[str, Any]]], listings: Sequence[WatchedListing]
) -> list[DailyBar]:
    """Alpaca's {symbol: [bar]} -> one DailyBar per listing and New York trading date."""
    ids: dict[str, list[UUID]] = {}
    for listing in listings:
        ids.setdefault(alpaca_symbol(listing.ticker), []).append(listing.listing_id)
    out: list[DailyBar] = []
    for symbol, bars in by_symbol.items():
        for bar in bars:
            ts = datetime.fromisoformat(str(bar["t"]))
            day = (ts if ts.tzinfo else ts.replace(tzinfo=UTC)).astimezone(NEW_YORK).date()
            volume = bar.get("v")
            for listing_id in ids.get(symbol, []):
                out.append(
                    DailyBar(
                        listing_id,
                        day,
                        _dec(bar.get("o")),
                        _dec(bar.get("h")),
                        _dec(bar.get("l")),
                        _dec(bar.get("c")),
                        None if volume is None else int(volume),
                    )
                )
    return out


def due_session(now: datetime) -> date:
    """The trading day whose bars should be stored by now.

    Today once it's a trading day and past 18:00 New York; otherwise the previous trading
    day, so a restart on a Saturday or a holiday still fills the last session.
    """
    local = now.astimezone(NEW_YORK)
    today = local.date()
    if is_trading_day(today) and local.time() >= RUN_AFTER:
        return today
    return previous_trading_day(today)


def fetch_window(session_day: date) -> tuple[datetime, datetime]:
    """From a few trading days before `session_day` to the end of it, in UTC."""
    start = session_day
    for _ in range(LOOKBACK_TRADING_DAYS - 1):
        start = previous_trading_day(start)
    begin = datetime.combine(start, time(0), NEW_YORK).astimezone(UTC)
    end = datetime.combine(session_day + timedelta(days=1), time(0), NEW_YORK).astimezone(UTC)
    return begin, end


async def latest_stored(session: AsyncSession, listing_ids: Sequence[UUID]) -> date | None:
    """The oldest "newest bar" among these listings: when it's behind, a run is due.

    A listing with no bars at all counts as 1900-01-01, so a newly watched stock is fetched
    (a plain min() would skip it, as SQL aggregates ignore NULLs).
    """
    if not listing_ids:
        return None
    row = await session.execute(
        text(
            "SELECT min(latest) FROM (SELECT l.id, coalesce(max(p.d), DATE '1900-01-01') AS latest "
            "FROM unnest(CAST(:ids AS uuid[])) AS l(id) "
            "LEFT JOIN market.price_daily p ON p.listing_id = l.id GROUP BY l.id) AS t"
        ),
        {"ids": list(listing_ids)},
    )
    value = row.scalar()
    return value if isinstance(value, date) else None


async def upsert_bars(session: AsyncSession, bars: Sequence[DailyBar]) -> int:
    """Insert or correct bars; rows whose values didn't change are left alone.

    Returns how many bars were sent (a driver's executemany row count isn't reliable)."""
    if not bars:
        return 0
    await session.execute(
        text(
            "INSERT INTO market.price_daily (listing_id, d, open, high, low, close, volume) "
            "VALUES (:listing_id, :d, :open, :high, :low, :close, :volume) "
            "ON CONFLICT (listing_id, d) DO UPDATE SET open = EXCLUDED.open, "
            "high = EXCLUDED.high, low = EXCLUDED.low, close = EXCLUDED.close, "
            "volume = EXCLUDED.volume, known_at = now() "
            "WHERE (market.price_daily.open, market.price_daily.high, market.price_daily.low, "
            "market.price_daily.close, market.price_daily.volume) IS DISTINCT FROM "
            "(EXCLUDED.open, EXCLUDED.high, EXCLUDED.low, EXCLUDED.close, EXCLUDED.volume)"
        ),
        [b.__dict__ for b in bars],
    )
    return len(bars)
