"""Nasdaq Trader halts RSS: parsing, halt and resumption events, poll schedule."""

from collections.abc import Sequence
from datetime import UTC, datetime

import httpx
import pytest

from finance.ingest.adapters import halts as h
from finance.ingest.base import EventKind, NormalizedEvent

NOW = datetime(2026, 12, 29, 16, 0, tzinfo=UTC)


def _item(
    symbol: str,
    reason: str,
    halt_time: str = "10:32:15.120",
    resume_trade: str = "",
    resume_date: str = "",
    market: str = "NASDAQ",
    price: str = "",
) -> str:
    def tag(name: str, value: str) -> str:
        return f"<ndaq:{name}>{value}</ndaq:{name}>" if value else f"<ndaq:{name} />"

    return f"""<item>
      <title>{symbol}</title>
      <pubDate>Tue, 29 Dec 2026 05:00:00 GMT</pubDate>
      {tag("HaltDate", "12/29/2026")}{tag("HaltTime", halt_time)}{tag("IssueSymbol", symbol)}
      {tag("IssueName", f"{symbol} Corp Common Stock")}{tag("Market", market)}
      {tag("ReasonCode", reason)}{tag("PauseThresholdPrice", price)}
      {tag("ResumptionDate", resume_date)}{tag("ResumptionQuoteTime", "")}
      {tag("ResumptionTradeTime", resume_trade)}
      <description><![CDATA[<table><tr><td>{symbol}</td></tr></table>]]></description>
    </item>"""


def _feed(*items: str) -> bytes:
    return (
        '\ufeff<?xml version="1.0" encoding="utf-8"?>\n'
        '<rss version="2.0" xmlns:ndaq="http://www.nasdaqtrader.com/"><channel>'
        "<title>NASDAQTrader.com</title>" + "".join(items) + "</channel></rss>"
    ).encode()


def test_parse_halt_times_are_new_york() -> None:
    (halt,) = h.parse_feed(_feed(_item("ACME", "T1")))
    assert halt.symbol == "ACME" and halt.reason == "T1" and halt.market == "NASDAQ"
    assert halt.halted_at == datetime(2026, 12, 29, 15, 32, 15, 120000, tzinfo=UTC)
    assert halt.resumed_at is None


def test_share_class_symbols_match_listing_form() -> None:
    assert h.halt_ticker("BRK B") == "BRK.B"
    assert h.halt_ticker("brk-b") == "BRK.B"
    assert h.halt_ticker("BRK/B") == "BRK.B"


def test_halt_and_resumption_are_separate_events() -> None:
    feed = _feed(
        _item("ACME", "LUDP", resume_trade="10:37:15", resume_date="12/29/2026", price="12.34")
    )
    (halt,) = h.parse_feed(feed)
    first, second = h.normalize_halt(halt, NOW)
    assert first.kind is second.kind is EventKind.HALT
    reason = "LUDP: Volatility trading pause (limit up-limit down)"
    assert first.title == f"Trading halted: ACME ({reason})"
    assert "Pause threshold price 12.34" in (first.body or "")
    assert second.title is not None and second.title.startswith("Trading resumed: ACME")
    assert second.published_at == datetime(2026, 12, 29, 15, 37, 15, tzinfo=UTC)
    assert first.source_item_id != second.source_item_id
    assert second.source_item_id.startswith(first.source_item_id)
    assert first.tickers == ["ACME"] and first.url is None
    assert first.entities == [f"HALT:{first.source_item_id}"]
    assert second.raw["event"] == "resumption"


def test_reason_codes() -> None:
    assert h.reason_text("t1") == "News pending"
    assert h.reason_text("H10") == "SEC trading suspension"
    assert h.reason_text("ZZ9") == "reason not listed"


def test_unreadable_items_are_skipped() -> None:
    broken = "<item><title>X</title></item>"
    assert [x.symbol for x in h.parse_feed(_feed(broken, _item("ACME", "T1")))] == ["ACME"]


@pytest.mark.parametrize(
    ("moment", "due"),
    [
        (datetime(2026, 12, 29, 15, 3, tzinfo=UTC), True),  # 10:03 New York, trading day
        (datetime(2026, 12, 29, 9, 3, tzinfo=UTC), True),  # 04:03, pre-market
        (datetime(2026, 12, 30, 2, 3, tzinfo=UTC), False),  # 21:03, closed
        (datetime(2026, 12, 30, 2, 10, tzinfo=UTC), True),  # closed, 10-minute mark
        (datetime(2026, 12, 25, 15, 3, tzinfo=UTC), False),  # Christmas
    ],
)
def test_poll_due(moment: datetime, due: bool) -> None:
    assert h.poll_due(moment) is due


class _Sink:
    def __init__(self, fail: bool = False) -> None:
        self.events: list[NormalizedEvent] = []
        self.fail = fail

    async def ingest(self, events: Sequence[NormalizedEvent]) -> set[str]:
        self.events.extend(events)
        return set() if self.fail else {ev.source_item_id for ev in events}


async def test_poller_filters_watched_and_adds_the_resumption_later() -> None:
    feeds = [
        _feed(_item("ACME", "T1"), _item("OTHR", "T1")),
        _feed(_item("ACME", "T1", resume_trade="11:00:00"), _item("OTHR", "T1")),
    ]

    async def fetch() -> bytes:
        return feeds.pop(0)

    sink = _Sink()
    poller = h.HaltsPoller(fetch=fetch, ingest=sink.ingest)
    assert await poller.poll({"ACME"}, NOW) == (1, True)
    assert await poller.poll({"ACME"}, NOW) == (1, True)  # only the resumption is new
    assert [ev.raw["event"] for ev in sink.events] == ["halt", "resumption"]


async def test_fetch_feed_uses_its_own_user_agent() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=_feed(_item("ACME", "T1")))

    body = await h.fetch_feed(httpx.MockTransport(handler))
    assert h.parse_feed(body)[0].symbol == "ACME"
    assert seen[0].headers["user-agent"] == "finance-platform halts poller"


def test_a_scheduled_resumption_waits_until_its_time() -> None:
    (halt,) = h.parse_feed(_feed(_item("ACME", "T1", resume_trade="11:30:00")))
    assert [ev.raw["event"] for ev in h.normalize_halt(halt, NOW)] == ["halt"]
    later = NOW.replace(minute=31)
    assert [ev.raw["event"] for ev in h.normalize_halt(halt, later)] == ["halt", "resumption"]


def test_a_changed_reason_code_is_the_same_halt() -> None:
    (t1,) = h.parse_feed(_feed(_item("ACME", "T1")))
    (t2,) = h.parse_feed(_feed(_item("ACME", "T2")))
    assert t1.halt_id == t2.halt_id


async def test_a_halt_that_keeps_failing_is_given_up() -> None:
    async def fetch() -> bytes:
        return _feed(_item("ACME", "T1"))

    poller = h.HaltsPoller(fetch=fetch, ingest=_Sink(fail=True).ingest)
    assert [(await poller.poll({"ACME"}, NOW))[1] for _ in range(3)] == [False, False, True]
    assert await poller.poll({"ACME"}, NOW) == (0, True)
