"""Pipeline batch handling without a database: failures, health reporting, NUL bytes."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from finance.ingest import pipeline as p
from finance.ingest.base import EventKind, NormalizedEvent

NOW = datetime(2026, 12, 29, 15, tzinfo=UTC)


def _ev(item: str, body: str = "text") -> NormalizedEvent:
    return NormalizedEvent(
        source="s",
        source_item_id=item,
        kind=EventKind.NEWS,
        published_at=NOW,
        received_at=NOW,
        title="t",
        body=body,
        raw={"k\x00": ["a\x00b", {"c": "\x00"}]},
    )


class _Pipe(p.IngestPipeline):
    async def process(self, ev: NormalizedEvent) -> p.IngestResult:
        if ev.source_item_id.startswith("bad"):
            raise RuntimeError("insert failed")
        if ev.source_item_id.startswith("old"):  # stored before: a redelivery
            return p.IngestResult(None, None, None, ())
        return p.IngestResult(uuid4(), uuid4(), None, ())


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, tuple[Any, ...]]]:
    seen: list[tuple[str, tuple[Any, ...]]] = []

    @asynccontextmanager
    async def fake_session(engine: object = None) -> AsyncIterator[object]:
        yield object()

    async def items(session: object, *args: Any) -> None:
        seen.append(("items", args))

    async def error(session: object, *args: Any) -> None:
        seen.append(("error", args))
        raise ConnectionError("database down")  # reporting itself fails

    monkeypatch.setattr(p, "shared_session", fake_session)
    monkeypatch.setattr(p.health, "record_items", items)
    monkeypatch.setattr(p.health, "record_error", error)
    return seen


async def test_a_failing_event_and_failing_report_dont_stop_the_batch(
    calls: list[tuple[str, tuple[Any, ...]]],
) -> None:
    results = await _Pipe().ingest("s", [_ev("bad1"), _ev("ok1"), _ev("ok2")])
    assert len(results) == 2
    assert [c[0] for c in calls] == ["error", "items"]
    # Only the events that went through count as items.
    assert calls[1][1][:2] == ("s", 2)


async def test_no_items_reported_when_all_fail(calls: list[tuple[str, tuple[Any, ...]]]) -> None:
    await _Pipe().ingest("s", [_ev("bad1"), _ev("bad2")])
    assert [c[0] for c in calls] == ["error", "error"]


def test_nul_characters_are_removed() -> None:
    ev = p._without_nul(_ev("i\x00d", "bo\x00dy"))
    assert (ev.source_item_id, ev.body) == ("id", "body")
    assert ev.raw == {"k": ["ab", {"c": ""}]}


async def test_lag_counts_only_items_stored_now(calls: list[tuple[str, tuple[Any, ...]]]) -> None:
    # After a restart a feed is read again from the top: the copies we already hold are
    # hours old and must not make the source look slow (D-148). They still count as items.
    stale = _ev("old1").model_copy(update={"published_at": NOW - timedelta(hours=20)})
    fresh = _ev("new1").model_copy(update={"published_at": NOW - timedelta(seconds=30)})
    await _Pipe().ingest("s", [stale, fresh])
    assert calls == [("items", ("s", 2, [30_000]))]
