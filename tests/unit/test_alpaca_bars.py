"""Daily bars: parsing, which session is due (holidays, weekends), fetch window."""

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from finance.ingest.adapters.alpaca_bars import due_session, fetch_window, parse_bars
from finance.ingest.watchlist import WatchedListing

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "alpaca"


def test_parse_bars_maps_symbols_and_new_york_dates() -> None:
    acme = WatchedListing("ACMR", "XNAS", uuid4())
    brk = WatchedListing("BRK-B", "XNYS", uuid4())  # SEC-style ticker
    parsed = parse_bars(json.loads((FIX / "bars_daily.json").read_text())["bars"], [acme, brk])
    by = {(b.listing_id, b.d): b for b in parsed}
    assert len(parsed) == 3
    first = by[(acme.listing_id, date(2026, 12, 24))]
    assert (first.open, first.close, first.volume) == (Decimal("26.1"), Decimal("26.5"), 1203400)
    assert by[(brk.listing_id, date(2026, 12, 28))].close == Decimal("500.55")


def test_unwatched_symbols_are_ignored() -> None:
    bars = {"ZZZZ": [{"t": "2026-12-28T05:00:00Z", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}]}
    assert parse_bars(bars, [WatchedListing("ACMR", "XNAS", uuid4())]) == []


@pytest.mark.parametrize(
    ("moment", "due"),
    [
        (datetime(2026, 12, 29, 22, 0, tzinfo=UTC), date(2026, 12, 28)),  # 17:00 NY: not yet
        (datetime(2026, 12, 29, 23, 30, tzinfo=UTC), date(2026, 12, 29)),  # 18:30 NY
        (datetime(2026, 12, 26, 1, 0, tzinfo=UTC), date(2026, 12, 24)),  # Christmas evening
        (datetime(2027, 1, 2, 17, 0, tzinfo=UTC), date(2026, 12, 31)),  # Saturday
        (datetime(2026, 11, 27, 23, 30, tzinfo=UTC), date(2026, 11, 27)),  # early close day
    ],
)
def test_due_session(moment: datetime, due: date) -> None:
    assert due_session(moment) == due


def test_fetch_window_spans_five_trading_days() -> None:
    start, end = fetch_window(date(2026, 12, 29))
    # 12-29, 12-28, 12-24, 12-23, 12-22 (Christmas and the weekend skipped).
    assert start == datetime(2026, 12, 22, 5, 0, tzinfo=UTC)
    assert end == datetime(2026, 12, 30, 5, 0, tzinfo=UTC)
