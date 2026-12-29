"""Finnhub client and company news: key handling, parsing, round-robin (D-144)."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from finance.core.logging import configure_logging
from finance.ingest.adapters import finnhub as f
from finance.ingest.adapters import finnhub_earnings as fe
from finance.ingest.base import EventKind, RawItem
from finance.ingest.watchlist import WatchedListing

KEY = "fake-finnhub-key-" + "x" * 8  # test-only
NOW = datetime(2026, 12, 29, 15, 0, tzinfo=UTC)

# Shaped like Finnhub's documented /company-news answer.
NEWS = {
    "category": "company",
    "datetime": int((NOW - timedelta(minutes=3)).timestamp()),
    "headline": "Acme &amp; Beta sign a $2 billion supply deal",
    "id": 125_001,
    "image": "",
    "related": "BRK.B",
    "source": "SomeWire",
    "summary": "<p>Acme said revenue would rise 5%.</p>",
    "url": "https://example.com/acme-deal?utm_source=finnhub",
}


def _client(handler: httpx.MockTransport) -> f.FinnhubClient:
    base = "https://finnhub.test/api/v1"
    return f.FinnhubClient(SecretStr(KEY), base_url=base, transport=handler)


async def test_key_goes_in_a_header_never_the_url() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=[NEWS])

    client = _client(httpx.MockTransport(handler))
    items = await client.company_news("BRK-B", date(2026, 12, 28), date(2026, 12, 29))
    await client.aclose()
    assert items == [NEWS]
    (req,) = seen
    assert req.headers["X-Finnhub-Token"] == KEY
    assert KEY not in str(req.url) and "token" not in str(req.url)
    assert req.url.params["symbol"] == "BRK.B"  # Finnhub's share-class form
    assert (req.url.params["from"], req.url.params["to"]) == ("2026-12-28", "2026-12-29")


async def test_errors_never_carry_the_key(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO", json_output=False)

    def echo_key(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": f"Invalid API key {KEY}"})

    client = _client(httpx.MockTransport(echo_key))
    with pytest.raises(f.FinnhubError) as info:
        await client.company_news("ACME", date(2026, 12, 28), date(2026, 12, 29))
    assert KEY not in str(info.value) and "***" in str(info.value)

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    client = _client(httpx.MockTransport(boom))
    with pytest.raises(f.FinnhubError) as info:
        await client.earnings_calendar(date(2026, 12, 1), date(2027, 1, 1))
    assert str(info.value) == "/calendar/earnings: ConnectError"
    assert KEY not in capsys.readouterr().out


async def test_rate_limit_and_bad_answers() -> None:
    client = _client(httpx.MockTransport(lambda r: httpx.Response(429)))
    with pytest.raises(f.FinnhubRateLimited):
        await client.company_news("ACME", date(2026, 12, 28), date(2026, 12, 29))
    client = _client(httpx.MockTransport(lambda r: httpx.Response(200, json={"oops": 1})))
    with pytest.raises(f.FinnhubError, match="unexpected"):
        await client.company_news("ACME", date(2026, 12, 28), date(2026, 12, 29))
    with pytest.raises(f.FinnhubError, match="unexpected"):
        await client.earnings_calendar(date(2026, 12, 28), date(2026, 12, 29))


def test_normalize_news() -> None:
    (ev,) = f.normalize_news(
        RawItem(source=f.NEWS_SOURCE, source_item_id="125001", payload=NEWS, received_at=NOW)
    )
    assert (ev.source, ev.source_item_id, ev.kind) == ("finnhub_news", "125001", EventKind.NEWS)
    assert ev.title == "Acme & Beta sign a $2 billion supply deal"
    assert ev.body == "Acme said revenue would rise 5%."
    assert ev.tickers == ["BRK.B"]  # the stored form, so matching links
    assert ev.published_at == NOW - timedelta(minutes=3)
    assert {(n.kind, n.value) for n in ev.numbers} == {("money", 2e9), ("percent", 5.0)}


def test_normalize_news_edge_cases() -> None:
    def item(**kw: object) -> RawItem:
        return RawItem(
            source=f.NEWS_SOURCE, source_item_id="1", payload={**NEWS, **kw}, received_at=NOW
        )

    assert f.normalize_news(item(id=None)) == []
    assert f.normalize_news(item(headline="", summary="")) == []
    future = int((NOW + timedelta(hours=1)).timestamp())
    assert f.normalize_news(item(datetime=future))[0].published_at == NOW  # clock skew
    assert f.normalize_news(item(datetime=0))[0].published_at is None


def test_merge_by_id_unions_symbols() -> None:
    merged = f.merge_by_id([{**NEWS, "related": "AAA"}, {**NEWS, "related": "BBB"}, {"id": None}])
    assert len(merged) == 1 and merged[0]["related"] == "AAA,BBB"


def test_recent_drops_old_items() -> None:
    old = {**NEWS, "id": 2, "datetime": int((NOW - timedelta(hours=30)).timestamp())}
    undated = {**NEWS, "id": 3, "datetime": None}
    assert [p["id"] for p in f.recent([NEWS, old, undated], NOW)] == [125_001, 3]


def test_round_robin_visits_everyone_within_budget() -> None:
    rr = f.RoundRobin()
    syms = ["A", "B", "C", "D", "E"]
    assert rr.next(syms, 2) == ["A", "B"]
    assert rr.next(syms, 2) == ["C", "D"]
    assert rr.next(syms, 2) == ["E", "A"]
    assert rr.next(syms, 10) == ["B", "C", "D", "E", "A"]  # never more than the list
    assert rr.next([], 5) == [] and rr.next(syms, 0) == []
    # A changed list keeps going from about the same place, nobody starved.
    assert len(rr.next(["A", "B"], 1)) == 1


def test_news_window_is_yesterday_and_today_utc() -> None:
    late = datetime(2026, 12, 29, 23, 30, tzinfo=UTC)
    assert f.news_window(late) == (date(2026, 12, 28), date(2026, 12, 29))


# --- earnings calendar parsing -----------------------------------------------------------


def _listing(ticker: str) -> WatchedListing:
    return WatchedListing(ticker, "XNAS", uuid4())


def test_parse_calendar_keeps_watched_and_cleans_values() -> None:
    acme, brk = _listing("ACME"), _listing("BRK.B")  # as the SEC refresh stores it
    items = [
        {"symbol": "ACME", "date": "2027-01-26", "hour": "AMC", "quarter": 4, "year": 2026,
         "epsEstimate": 1.234567891, "revenueEstimate": 123456789.987, "epsActual": None,
         "revenueActual": None},
        {"symbol": "BRK.B", "date": "2027-02-20", "hour": "", "quarter": 4, "year": 2026,
         "epsEstimate": None, "revenueEstimate": None},
        {"symbol": "NOTWATCHED", "date": "2027-01-27", "quarter": 4, "year": 2026},
        {"symbol": "ACME", "date": "2027-04-26", "hour": "weird", "quarter": 5, "year": 2027},
        {"symbol": "ACME", "date": "bad", "hour": "bmo", "quarter": 1, "year": "x"},
    ]  # fmt: skip
    rows = {r.listing_id: r for r in fe.parse_calendar(items, [acme, brk])}
    assert set(rows) == {acme.listing_id, brk.listing_id}
    a = rows[acme.listing_id]
    assert (a.fiscal_year, a.fiscal_quarter, a.report_date, a.report_hour) == (
        2026,
        4,
        date(2027, 1, 26),
        "amc",
    )
    assert a.eps_estimate == Decimal("1.234568")  # rounded like NUMERIC(18, 6)
    assert a.revenue_estimate == Decimal("123456789.99")
    assert rows[brk.listing_id].report_hour == ""


def test_calendar_window() -> None:
    assert fe.window(date(2026, 12, 29), 60) == (date(2026, 12, 22), date(2027, 2, 27))
    assert fe.window(date(2026, 12, 29), -5)[1] == date(2026, 12, 29)


def test_values_too_big_for_the_columns_are_unknown_not_fatal() -> None:
    acme = _listing("ACME")
    items = [
        {"symbol": "ACME", "date": "2027-01-26", "quarter": 4, "year": 2026,
         "epsEstimate": 1e13, "revenueEstimate": 1e27, "epsActual": "1e999999999",
         "revenueActual": 9.99e21},
    ]  # fmt: skip
    (row,) = fe.parse_calendar(items, [acme])
    assert (row.eps_estimate, row.revenue_estimate, row.eps_actual) == (None, None, None)
    assert row.revenue_actual == Decimal("9990000000000000000000.00")
