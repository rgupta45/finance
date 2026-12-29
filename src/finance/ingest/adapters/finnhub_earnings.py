"""Finnhub's free earnings calendar into market.earnings_calendar, point in time (D-132, D-133).

One call returns every US company reporting in the window; only watched listings are kept
(D-132: held or watched companies). A row is added only when something changed since the
last row for that listing and quarter: `known_at` then says when we learned each value, so
"the consensus as it stood before the release" can always be read back.

Values are rounded to the column precision before comparing, so an unchanged estimate
never writes a new row.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from finance.ingest.adapters.finnhub import from_finnhub_symbol
from finance.ingest.normalize import canonical_ticker
from finance.ingest.watchlist import WatchedListing

SOURCE = "finnhub_earnings"
HOURS = frozenset({"bmo", "amc", "dmh"})
DAYS_BACK = 7  # actuals arrive after the release: keep re-reading the past week
# Column steps and limits: NUMERIC(18, 6) and NUMERIC(24, 2). A value outside them is
# stored as unknown rather than failing the whole calendar.
_EPS, _EPS_LIMIT = Decimal("0.000001"), Decimal(10) ** 12
_REVENUE, _REVENUE_LIMIT = Decimal("0.01"), Decimal(10) ** 22


@dataclass(frozen=True)
class EarningsRow:
    listing_id: UUID
    fiscal_year: int
    fiscal_quarter: int
    report_date: date | None
    report_hour: str
    eps_estimate: Decimal | None
    revenue_estimate: Decimal | None
    eps_actual: Decimal | None
    revenue_actual: Decimal | None


def _dec(value: Any, step: Decimal, limit: Decimal) -> Decimal | None:
    """`value` rounded to the column's step; None if unreadable or too big for the column."""
    if value is None or isinstance(value, bool):
        return None
    try:
        d = Decimal(str(value))
        if not d.is_finite() or abs(d) >= limit:
            return None
        return d.quantize(step)
    except ArithmeticError:  # InvalidOperation, Overflow
        return None


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def window(today: date, days_ahead: int) -> tuple[date, date]:
    return today - timedelta(days=DAYS_BACK), today + timedelta(days=max(days_ahead, 0))


def parse_calendar(
    items: Sequence[dict[str, Any]], listings: Sequence[WatchedListing]
) -> list[EarningsRow]:
    """Finnhub calendar entries for watched listings, cleaned. Bad entries are skipped."""
    ids: dict[str, list[UUID]] = {}
    for listing in listings:
        ids.setdefault(canonical_ticker(listing.ticker), []).append(listing.listing_id)
    out: dict[tuple[UUID, int, int], EarningsRow] = {}
    for item in items:
        targets = ids.get(from_finnhub_symbol(str(item.get("symbol") or "")))
        year, quarter = _int(item.get("year")), _int(item.get("quarter"))
        if not targets or year is None or quarter not in (1, 2, 3, 4):
            continue
        hour = str(item.get("hour") or "").lower()
        for listing_id in targets:
            # Keyed by quarter: if Finnhub lists a quarter twice, the last entry wins.
            out[(listing_id, year, quarter)] = EarningsRow(
                listing_id=listing_id,
                fiscal_year=year,
                fiscal_quarter=quarter,
                report_date=_date(item.get("date")),
                report_hour=hour if hour in HOURS else "",
                eps_estimate=_dec(item.get("epsEstimate"), _EPS, _EPS_LIMIT),
                revenue_estimate=_dec(item.get("revenueEstimate"), _REVENUE, _REVENUE_LIMIT),
                eps_actual=_dec(item.get("epsActual"), _EPS, _EPS_LIMIT),
                revenue_actual=_dec(item.get("revenueActual"), _REVENUE, _REVENUE_LIMIT),
            )
    return list(out.values())


_INSERT_IF_CHANGED = """
WITH latest AS (
  SELECT report_date, report_hour, eps_estimate, revenue_estimate, eps_actual, revenue_actual
  FROM market.earnings_calendar
  WHERE listing_id = :listing_id AND fiscal_year = :fiscal_year
    AND fiscal_quarter = :fiscal_quarter
  ORDER BY known_at DESC LIMIT 1
)
INSERT INTO market.earnings_calendar (listing_id, fiscal_year, fiscal_quarter, report_date,
  report_hour, eps_estimate, revenue_estimate, eps_actual, revenue_actual, source, known_at)
SELECT :listing_id, :fiscal_year, :fiscal_quarter, :report_date, :report_hour,
  :eps_estimate, :revenue_estimate, :eps_actual, :revenue_actual, 'finnhub', :known_at
WHERE NOT EXISTS (
  SELECT 1 FROM latest l WHERE
    (l.report_date, l.report_hour, l.eps_estimate, l.revenue_estimate, l.eps_actual,
     l.revenue_actual)
    IS NOT DISTINCT FROM
    (CAST(:report_date AS date), CAST(:report_hour AS text),
     CAST(:eps_estimate AS numeric), CAST(:revenue_estimate AS numeric),
     CAST(:eps_actual AS numeric), CAST(:revenue_actual AS numeric))
)
RETURNING 1
"""


async def store_calendar(
    session: AsyncSession, rows: Sequence[EarningsRow], known_at: datetime
) -> int:
    """Add a point-in-time row for each listing-quarter whose values changed. Returns how many."""
    added = 0
    for row in rows:
        result = await session.execute(
            text(_INSERT_IF_CHANGED), {**row.__dict__, "known_at": known_at}
        )
        added += 1 if result.first() is not None else 0
    return added
