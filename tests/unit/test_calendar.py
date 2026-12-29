"""NYSE calendar: sessions, holidays, early closes (LLD 3.7)."""

from datetime import UTC, date, datetime

import pytest

from finance.core import calendar as cal


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (datetime(2026, 12, 29, 8, 30, tzinfo=UTC), "closed"),  # 03:30 New York
        (datetime(2026, 12, 29, 14, 0, tzinfo=UTC), "pre"),
        (datetime(2026, 12, 29, 15, 0, tzinfo=UTC), "regular"),
        (datetime(2026, 12, 29, 21, 30, tzinfo=UTC), "post"),
        (datetime(2026, 12, 30, 1, 30, tzinfo=UTC), "closed"),  # 20:30 New York
        (datetime(2026, 12, 25, 15, 0, tzinfo=UTC), "closed"),  # Christmas
        (datetime(2027, 1, 2, 15, 0, tzinfo=UTC), "closed"),  # Saturday
        # Day after Thanksgiving closes at 13:00 New York; after-hours still runs.
        (datetime(2026, 11, 27, 17, 30, tzinfo=UTC), "regular"),
        (datetime(2026, 11, 27, 18, 30, tzinfo=UTC), "post"),
    ],
)
def test_session(moment: datetime, expected: str) -> None:
    assert cal.session(moment) == expected


def test_early_close_hours() -> None:
    hours = cal.regular_hours(date(2026, 11, 27))
    assert hours is not None
    assert hours[1] == datetime(2026, 11, 27, 18, 0, tzinfo=UTC)
    assert cal.regular_hours(date(2026, 12, 25)) is None


def test_market_hours_and_previous_day() -> None:
    pre = datetime(2026, 12, 29, 14, 0, tzinfo=UTC)
    assert not cal.is_market_hours(pre)
    assert cal.is_market_hours(pre, extended=True)
    assert cal.previous_trading_day(date(2026, 12, 28)) == date(2026, 12, 24)  # over Christmas
    assert cal.is_trading_day(date(2026, 12, 24))


def test_naive_times_are_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        cal.session(datetime(2026, 12, 29, 15, 0))
