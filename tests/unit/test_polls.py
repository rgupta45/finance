"""Finnhub and press poll loops with fakes: budgets, rate limits, per-feed health (D-144)."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from finance.ingest import polls as polls_module
from finance.ingest.adapters import finnhub as f
from finance.ingest.adapters import press as p
from finance.ingest.base import NormalizedEvent, RawItem
from finance.ingest.pipeline import IngestResult
from finance.ingest.stats import SourceStats, format_table
from finance.ingest.watchlist import WatchedListing

NOW = datetime(2026, 12, 29, 15, 0, tzinfo=UTC)


def _news(item_id: int, symbol: str) -> dict[str, Any]:
    return {
        "id": item_id,
        "datetime": int((NOW - timedelta(minutes=1)).timestamp()),
        "headline": f"News {item_id} about {symbol}",
        "summary": "Something happened",
        "related": symbol,
        "url": f"https://example.com/{item_id}",
    }


class FakeFinnhub:
    def __init__(self, limit_after: int | None = None) -> None:
        self.calls: list[str] = []
        self.limit_after = limit_after

    async def company_news(self, symbol: str, start: date, end: date) -> list[dict[str, Any]]:
        if self.limit_after is not None and len(self.calls) >= self.limit_after:
            raise f.FinnhubRateLimited("/company-news: rate limited")
        self.calls.append(symbol)
        return [_news(1, symbol), _news(100 + len(self.calls), symbol)]


class FakePipeline:
    def __init__(self, fail_ids: set[str] = frozenset()) -> None:  # type: ignore[assignment]
        self.batches: list[tuple[str, list[NormalizedEvent]]] = []
        self.fail_ids = fail_ids

    async def ingest(self, source: str, events: Sequence[NormalizedEvent]) -> list[IngestResult]:
        self.batches.append((source, list(events)))
        return [
            IngestResult(uuid4(), uuid4(), None, ())
            for e in events
            if e.source_item_id not in self.fail_ids
        ]


class FakeReader:
    def __init__(self, answers: dict[str, list[RawItem] | Exception | None]) -> None:
        self.answers = answers

    async def read(self, source: str, url: str, now: datetime) -> list[RawItem] | None:
        answer = self.answers[source]
        if isinstance(answer, Exception):
            raise answer
        return answer


class Polls(polls_module.NewsPolls):
    def __init__(self, **kw: Any) -> None:
        super().__init__(engine=None, pipeline=kw.pop("pipeline"), lock=asyncio.Lock(), **kw)  # type: ignore[arg-type]
        self.tickers = ["AAA", "BBB", "CCC"]
        self.settings: dict[str, Any] = {
            f.CALLS_PER_MINUTE.key: 2,
            p.FEEDS.key: {"press_a": "https://a.test", "press_b": "https://b.test"},
        }

    async def watched(self) -> list[WatchedListing]:
        return [WatchedListing(t, "XNAS", uuid4()) for t in self.tickers]

    async def setting(self, key: str) -> Any:
        return self.settings[key]


@pytest.fixture
def health(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, tuple[Any, ...]]]:
    seen: list[tuple[str, tuple[Any, ...]]] = []

    async def fake_report(engine: object, fn: Callable[..., Awaitable[None]], *args: Any) -> None:
        seen.append((fn.__name__, args))

    monkeypatch.setattr(polls_module, "report", fake_report)
    return seen


async def test_finnhub_news_respects_the_budget_and_merges(health: list[Any]) -> None:
    pipe, client = FakePipeline(), FakeFinnhub()
    polls = Polls(pipeline=pipe, finnhub=client, feeds=None)
    assert await polls.finnhub_news_once(NOW) == 3  # id 1 (merged over 2 symbols) + 2 others
    assert client.calls == ["AAA", "BBB"]  # budget 2
    ((source, events),) = pipe.batches
    merged = next(e for e in events if e.source_item_id == "1")
    assert source == "finnhub_news" and merged.tickers == ["AAA", "BBB"]
    assert health == [("record_alive", ("finnhub_news",))]
    # Next minute: the rest of the list, and id 1 is already handled.
    await polls.finnhub_news_once(NOW)
    assert client.calls[2:] == ["CCC", "AAA"]
    assert "1" not in {e.source_item_id for e in pipe.batches[1][1]}


async def test_rate_limit_keeps_what_was_read_and_reports(health: list[Any]) -> None:
    pipe = FakePipeline()
    polls = Polls(pipeline=pipe, finnhub=FakeFinnhub(limit_after=1), feeds=None)
    with pytest.raises(f.FinnhubRateLimited):
        await polls.finnhub_news_once(NOW)
    assert len(pipe.batches) == 1  # the first symbol's items were stored
    assert health == []  # no "alive": run_every books the error


async def test_failed_items_are_retried(health: list[Any]) -> None:
    pipe = FakePipeline(fail_ids={"101"})
    polls = Polls(pipeline=pipe, finnhub=FakeFinnhub(), feeds=None)
    polls.tickers = ["AAA"]
    await polls.finnhub_news_once(NOW)
    assert health == []  # not all stored: no "alive"
    pipe.fail_ids = set()
    await polls.finnhub_news_once(NOW)
    assert "1" in {e.source_item_id for e in pipe.batches[1][1]}  # tried again


async def test_press_feeds_report_health_each(health: list[Any]) -> None:
    item = RawItem(
        source="press_a",
        source_item_id="r1",
        payload={"id": "r1", "title": "Acme news", "summary": "Body", "link": "", "published": None,
                 "tags": [], "companies": []},
        received_at=NOW,
    )  # fmt: skip
    pipe = FakePipeline()
    reader = FakeReader({"press_a": [item], "press_b": p.FeedError("press_b: HTTP 500")})
    polls = Polls(pipeline=pipe, finnhub=None, feeds=reader)
    assert await polls.press_once(NOW) == 1
    assert [s for s, _ in pipe.batches] == ["press_a"]
    assert ("record_alive", ("press_a",)) in health
    assert ("record_error", ("press_b", "press_b: HTTP 500")) in health
    # Unchanged feed (304): alive, nothing stored.
    health.clear()
    reader.answers = {"press_a": None, "press_b": None}
    assert await polls.press_once(NOW) == 0
    assert health == [("record_alive", ("press_a",)), ("record_alive", ("press_b",))]


async def test_unexpected_errors_are_logged_by_type_only(health: list[Any]) -> None:
    reader = FakeReader({"press_a": RuntimeError("https://secret.test/?k=1"), "press_b": None})
    polls = Polls(pipeline=FakePipeline(), finnhub=None, feeds=reader)
    await polls.press_once(NOW)
    assert ("record_error", ("press_a", "RuntimeError")) in health


def test_loops_only_for_configured_sources() -> None:
    stop = asyncio.Event()
    none = Polls(pipeline=FakePipeline(), finnhub=None, feeds=None)
    assert none.loops(stop) == []
    both = Polls(pipeline=FakePipeline(), finnhub=FakeFinnhub(), feeds=FakeReader({}))
    loops = both.loops(stop)
    assert len(loops) == 3
    for coro in loops:
        coro.close()


def test_stats_table() -> None:
    lines = format_table(
        [
            SourceStats("alpaca_news", 10, 4, 3, 30.0, 90.0),
            SourceStats("press_prnewswire", 5, 0, 0, None, None),
        ]
    )
    assert lines[1].split() == ["alpaca_news", "10", "4", "3", "75", "0.5", "1.5"]
    assert lines[2].split() == ["press_prnewswire", "5", "0", "0", "-", "-", "-"]
