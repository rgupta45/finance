"""US market calendar (LLD 3.7): trading days, sessions and early closes for NYSE (XNYS).

Uses `exchange_calendars` (Apache-2.0) for holidays and early closes. Extended hours aren't
in that library, so they are fixed here: pre-market from 04:00 and after-hours until 20:00
New York time, on trading days only (the hours Alpaca and the US venues use).

User quiet-time helpers (`is_quiet`, `next_quiet_end`) belong to alerting and arrive with
milestone 1a.3.
"""

from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from typing import Literal
from zoneinfo import ZoneInfo

import exchange_calendars as xcals
import pandas as pd

NEW_YORK = ZoneInfo("America/New_York")
PRE_MARKET_OPEN = time(4, 0)
AFTER_HOURS_CLOSE = time(20, 0)

Session = Literal["pre", "regular", "post", "closed"]


@lru_cache(maxsize=1)
def _xnys() -> xcals.ExchangeCalendar:
    # Loading takes a moment, so it's built once per process. The library's default range
    # runs about a year ahead, far past any process's lifetime between deploys.
    return xcals.get_calendar("XNYS")


def _utc(now: datetime) -> datetime:
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    return now.astimezone(UTC)


def is_trading_day(d: date) -> bool:
    """True if NYSE holds a regular session on this New York calendar date."""
    return bool(_xnys().is_session(pd.Timestamp(d)))


def regular_hours(d: date) -> tuple[datetime, datetime] | None:
    """The regular session's open and close in UTC (early closes included), or None."""
    if not is_trading_day(d):
        return None
    cal, day = _xnys(), pd.Timestamp(d)
    return (
        cal.session_open(day).to_pydatetime().astimezone(UTC),
        cal.session_close(day).to_pydatetime().astimezone(UTC),
    )


def session(now: datetime) -> Session:
    """Which part of the trading day `now` falls in, for US equities."""
    local = _utc(now).astimezone(NEW_YORK)
    hours = regular_hours(local.date())
    if hours is None:
        return "closed"
    open_, close = hours
    utc_now = _utc(now)
    if open_ <= utc_now < close:
        return "regular"
    if local.time() >= PRE_MARKET_OPEN and utc_now < open_:
        return "pre"
    # After an early close (13:00), after-hours still runs to 20:00.
    if utc_now >= close and local.time() < AFTER_HOURS_CLOSE:
        return "post"
    return "closed"


def is_market_hours(now: datetime, *, extended: bool = False) -> bool:
    """Regular session only, or with `extended`, pre-market and after-hours too."""
    s = session(now)
    return s == "regular" or (extended and s in ("pre", "post"))


def previous_trading_day(d: date) -> date:
    """The last trading day strictly before `d`."""
    day = d - timedelta(days=1)
    while not is_trading_day(day):
        day -= timedelta(days=1)
    return day
