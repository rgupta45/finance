"""Alpaca news: normalize (fixtures), poll cursor, seen ids, stream ranking, REST client."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from finance.ingest.adapters.alpaca import (
    AlpacaClient,
    AlpacaError,
    AlpacaRateLimited,
    Credentials,
    alpaca_symbol,
)
from finance.ingest.adapters.alpaca_news import (
    AlpacaNews,
    PollCursor,
    SeenIds,
    fresh_items,
    normalize_news,
)
from finance.ingest.base import RawItem, SourceAdapter
from finance.ingest.watchlist import WatchedListing, split_for_stream

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "alpaca"
NOW = datetime(2026, 12, 29, 15, 0, 30, tzinfo=UTC)
CREDS = Credentials(SecretStr("fake-key-id"), SecretStr("fake-secret-value"))


def _load(name: str) -> Any:
    return json.loads((FIX / name).read_text())


def _raw(payload: dict[str, Any]) -> RawItem:
    return RawItem(source="alpaca_news", source_item_id="x", payload=payload, received_at=NOW)


def test_normalize_rest_item() -> None:
    item = _load("news_rest_page1.json")["news"][0]
    (ev,) = normalize_news(_raw(item))
    assert ev.source == "alpaca_news" and ev.source_item_id == "41000002"
    assert ev.kind == "news"
    assert ev.title is not None and ev.title.startswith("Acme Robotics (NASDAQ: ACMR)")
    assert ev.tickers == ["ACMR", "WDGT"]
    assert ev.published_at == datetime(2026, 12, 29, 14, 5, 12, tzinfo=UTC)
    assert ev.received_at == NOW
    found = {(n.kind, n.value) for n in ev.numbers}
    assert {("money", 2.1e9), ("per_share", 34.5), ("percent", 27.0)} <= found
    assert ev.url == item["url"]  # kept as sent; the pipeline cleans it for fingerprints
    assert ev.raw["id"] == 41000002


def test_normalize_falls_back_to_content_without_html() -> None:
    item = _load("news_rest_page1.json")["news"][1]
    (ev,) = normalize_news(_raw(item))
    assert ev.body == "Trading in Widgetco was halted pending news."


def test_normalize_stream_message() -> None:
    (msg,) = _load("news_stream_message.json")
    (ev,) = normalize_news(_raw(msg))
    assert ev.source_item_id == "41000010"
    assert {("money", 5.2e9), ("money", 4.9e9)} <= {(n.kind, n.value) for n in ev.numbers}


def test_normalize_rejects_empty_and_clamps_future_times() -> None:
    assert normalize_news(_raw({"id": 1, "headline": "", "summary": ""})) == []
    assert normalize_news(_raw({"headline": "no id"})) == []
    future = {"id": 2, "headline": "h", "created_at": "2027-01-01T00:00:00Z"}
    (ev,) = normalize_news(_raw(future))
    assert ev.published_at == NOW
    (bad,) = normalize_news(_raw({"id": 3, "headline": "h", "created_at": "not a date"}))
    assert bad.published_at is None


def test_seen_ids_skip_repeats_and_forget_oldest() -> None:
    seen = SeenIds(capacity=2)
    page = _load("news_rest_page1.json")["news"]
    fresh = fresh_items(page + page, seen, NOW)  # a repeated id appears once
    assert [r.source_item_id for r in fresh] == ["41000002", "41000001"]
    # Not marked by fresh_items: only once stored (the caller decides).
    assert len(fresh_items(page, seen, NOW)) == 2
    for r in fresh:
        seen.add(r.source_item_id)
    assert fresh_items(page, seen, NOW) == []
    seen.add("other")  # evicts the oldest
    assert "41000002" not in seen and "41000001" in seen


def test_poll_cursor() -> None:
    c = PollCursor()
    assert c.start(NOW) == NOW - timedelta(hours=1)  # first run, nothing stored
    c.resume_from = NOW - timedelta(minutes=30)
    assert c.start(NOW) == NOW - timedelta(minutes=35)  # newest stored, minus overlap
    c.resume_from = NOW - timedelta(days=3)
    assert c.start(NOW) == NOW - timedelta(hours=24)  # never further back than a day
    c.mark_polled(NOW - timedelta(minutes=1))
    assert c.start(NOW) == NOW - timedelta(minutes=6)  # then follows the polls


def test_split_for_stream_caps_and_ranks() -> None:
    listings = [WatchedListing(f"T{i:02d}", "XNAS", uuid4()) for i in range(35)][::-1]
    top, rest = split_for_stream(listings, 30)
    assert [x.ticker for x in top] == [f"T{i:02d}" for i in range(30)]
    assert len(rest) == 5
    assert split_for_stream(listings, 0)[0] == []
    by_reverse = split_for_stream(listings, 2, lambda xs: sorted(xs, reverse=True))[0]
    assert [x.ticker for x in by_reverse] == ["T34", "T33"]


def test_alpaca_symbol() -> None:
    assert alpaca_symbol("brk-b") == "BRK.B"
    assert alpaca_symbol("NVDA") == "NVDA"


def test_adapter_satisfies_the_protocol() -> None:
    async def symbols() -> list[str]:
        return []

    assert isinstance(AlpacaNews(AlpacaClient(CREDS), symbols), SourceAdapter)


# --- REST client ---------------------------------------------------------------------------


def _client(handler: Any) -> AlpacaClient:
    return AlpacaClient(CREDS, transport=httpx.MockTransport(handler))


async def test_news_follows_pages_and_sends_keys_in_headers_only() -> None:
    pages = [_load("news_rest_page1.json"), _load("news_rest_page2.json")]
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=pages[len(requests) - 1])

    items = await _client(handler).news(["ACMR", "WDGT"], NOW - timedelta(hours=1))
    assert [i["id"] for i in items] == [41000002, 41000001, 40999990]
    first, second = requests
    assert first.url.path == "/v1beta1/news"
    assert first.url.params["symbols"] == "ACMR,WDGT"
    assert first.url.params["start"] == "2026-12-29T14:00:30Z"
    assert first.url.params["sort"] == "desc"
    assert "page_token" not in first.url.params
    assert second.url.params["page_token"] == pages[0]["next_page_token"]
    assert first.headers["APCA-API-KEY-ID"] == "fake-key-id"
    assert "fake" not in str(first.url)


async def test_news_splits_many_symbols_into_calls() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.params["symbols"])
        return httpx.Response(200, json={"news": [], "next_page_token": None})

    await _client(handler).news([f"S{i}" for i in range(120)], NOW)
    assert [len(c.split(",")) for c in calls] == [50, 50, 20]


async def test_errors_name_the_endpoint_never_the_keys() -> None:
    def forbidden(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"message": "forbidden"})

    with pytest.raises(AlpacaError) as info:
        await _client(forbidden).news(["ACMR"], NOW)
    assert "403" in str(info.value)
    assert "fake-key-id" not in str(info.value) and "fake-secret" not in str(info.value)

    with pytest.raises(AlpacaRateLimited):
        await _client(lambda r: httpx.Response(429)).news(["ACMR"], NOW)

    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    with pytest.raises(AlpacaError, match="ConnectError"):
        await _client(broken).news(["ACMR"], NOW)


async def test_daily_bars_request() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_load("bars_daily.json"))

    out = await _client(handler).daily_bars(["ACMR", "BRK.B"], NOW, NOW, "iex")
    assert set(out) == {"ACMR", "BRK.B"} and len(out["ACMR"]) == 2
    params = seen[0].url.params
    assert (params["timeframe"], params["feed"], params["adjustment"]) == ("1Day", "iex", "raw")


def test_share_class_symbols_come_back_in_stored_form() -> None:
    payload = {"id": 9, "headline": "Berkshire news", "symbols": ["BRK.B", "aapl"]}
    (ev,) = normalize_news(_raw(payload))
    assert ev.tickers == ["BRK.B", "AAPL"]  # as ref.listing stores them, so matching links


async def test_news_raises_instead_of_returning_a_partial_window() -> None:
    def endless(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"news": [{"id": 1}], "next_page_token": "more"})

    with pytest.raises(AlpacaError, match="more than 3 pages"):
        await _client(endless).news(["ACMR"], NOW, max_pages=3)
