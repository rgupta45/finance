"""Press-release wires: feed parsing, normalization, conditional reads (D-144)."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from finance.ingest.adapters import press as p
from finance.ingest.base import EventKind

NOW = datetime(2026, 12, 29, 15, 0, tzinfo=UTC)

# Hand-written, shaped like the wires' RSS (GlobeNewswire puts stock tags in <category>).
GNW = b"""<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">
<channel><title>GlobeNewswire</title>
<item>
  <guid isPermaLink="true">https://www.globenewswire.com/news-release/2026/12/29/1/0/en/a.html</guid>
  <link>https://www.globenewswire.com/news-release/2026/12/29/1/0/en/a.html</link>
  <title>Acme Corp Reports Record Revenue of $2.5 Billion</title>
  <description>&lt;p&gt;Acme Corp (NASDAQ: ACME) reported revenue up 12%.&lt;/p&gt;</description>
  <pubDate>Tue, 29 Dec 2026 14:55 GMT</pubDate>
  <category domain="https://www.globenewswire.com/rss/stock">NASDAQ:ACME</category>
  <category domain="https://www.globenewswire.com/rss/stock">LSE:ACM</category>
  <category domain="https://www.globenewswire.com/rss/stock">NYSE American:BRK.X</category>
  <dc:contributor>Acme Corp</dc:contributor>
</item>
<item>
  <guid isPermaLink="false">gnw-2</guid>
  <title>Other news</title>
  <description>Nothing to see</description>
  <pubDate>Tue, 29 Dec 2026 14:50 GMT</pubDate>
</item>
<item><title>No id or link</title></item>
</channel></rss>"""


def _gnw(*, pub: str = "Tue, 29 Dec 2026 14:55 GMT", guid: str = "gnw-1") -> bytes:
    return (
        b'<?xml version="1.0"?><rss version="2.0"><channel><item><guid isPermaLink="false">'
        + guid.encode()
        + b"</guid><title>T</title><description>D</description><pubDate>"
        + pub.encode()
        + b"</pubDate></item></channel></rss>"
    )


def test_parse_feed_and_normalize() -> None:
    items = p.parse_feed("press_globenewswire", GNW, NOW)
    assert len(items) == 2  # the entry with neither id nor link is skipped
    first = items[0]
    assert first.payload["tags"] == ["NASDAQ:ACME", "LSE:ACM", "NYSE American:BRK.X"]
    assert first.payload["companies"] == ["Acme Corp"]
    (ev,) = p.normalize_press(first)
    assert ev.kind is EventKind.PRESS_RELEASE and ev.source == "press_globenewswire"
    assert ev.body == "Acme Corp (NASDAQ: ACME) reported revenue up 12%."
    assert ev.tickers == ["ACME", "BRK.X"]  # US exchanges only, in the stored form
    assert ev.published_at == datetime(2026, 12, 29, 14, 55, tzinfo=UTC)
    assert ("money", 2.5e9) in {(n.kind, n.value) for n in ev.numbers}


def test_publish_time_in_the_future_is_clamped() -> None:
    (item,) = p.parse_feed("press_x", _gnw(pub="Tue, 29 Dec 2026 16:00 GMT"), NOW)
    assert p.normalize_press(item)[0].published_at == NOW


def test_unreadable_feed_raises() -> None:
    with pytest.raises(p.FeedError, match="unreadable"):
        p.parse_feed("press_x", b"<html>not a feed", NOW)


def test_gap_detection() -> None:
    state = p.FeedState(last_ids={"a", "b"})
    assert state.gap_suspected({"c", "d"})
    assert not state.gap_suspected({"b", "c"})
    assert not p.FeedState().gap_suspected({"a"})  # first read


async def test_reader_uses_conditional_requests_and_reports_problems(
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls: list[httpx.Request] = []
    answers = [
        httpx.Response(
            200, content=_gnw(guid="one"), headers={"Last-Modified": "LM1", "ETag": "E1"}
        ),
        httpx.Response(304),
        httpx.Response(200, content=_gnw(guid="two")),
        httpx.Response(202, content=b""),
        httpx.Response(200, content=_gnw(pub="Fri, 25 Dec 2026 10:00 GMT")),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return answers.pop(0)

    reader = p.FeedReader(transport=httpx.MockTransport(handler))
    first = await reader.read("press_x", "https://wire.test/rss", NOW)
    assert first is not None and [i.source_item_id for i in first] == ["one"]
    assert "If-Modified-Since" not in calls[0].headers
    assert await reader.read("press_x", "https://wire.test/rss", NOW) is None  # 304
    assert calls[1].headers["If-Modified-Since"] == "LM1"
    assert calls[1].headers["If-None-Match"] == "E1"
    second = await reader.read("press_x", "https://wire.test/rss", NOW)
    assert second is not None and "releases may be missed" in caplog.text
    with pytest.raises(p.FeedError, match="HTTP 202"):
        await reader.read("press_x", "https://wire.test/rss", NOW)
    with pytest.raises(p.FeedError, match="stale"):
        await reader.read("press_x", "https://wire.test/rss", NOW + timedelta(hours=1))
    assert "python" not in calls[0].headers["User-Agent"].lower()
    await reader.aclose()


async def test_network_errors_become_feed_errors() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    reader = p.FeedReader(transport=httpx.MockTransport(boom))
    with pytest.raises(p.FeedError, match="press_x: ReadTimeout"):
        await reader.read("press_x", "https://wire.test/rss", NOW)


def test_every_default_feed_has_a_heartbeat_rule() -> None:
    from finance.ingest.sources import SOURCE_RULES

    assert set(p.FEEDS.default) <= set(SOURCE_RULES)


async def test_a_feed_stuck_on_304_still_goes_stale() -> None:
    answers = [httpx.Response(200, content=_gnw(), headers={"ETag": "E1"}), httpx.Response(304)]
    answers += [httpx.Response(304)]
    reader = p.FeedReader(transport=httpx.MockTransport(lambda r: answers.pop(0)))
    assert await reader.read("press_x", "https://wire.test/rss", NOW)
    assert await reader.read("press_x", "https://wire.test/rss", NOW + timedelta(hours=47)) is None
    with pytest.raises(p.FeedError, match="stale"):
        await reader.read("press_x", "https://wire.test/rss", NOW + timedelta(hours=49))
    await reader.aclose()


EMPTY = b'<?xml version="1.0"?><rss version="2.0"><channel><title>Wire</title></channel></rss>'


async def test_an_empty_feed_is_quiet_while_its_last_release_is_recent() -> None:
    # Seen in the soak: a one-category wire feed with no items over a holiday was logged as
    # a failure every minute. Quiet like a 304 while recent; stale after STALE_AFTER.
    answers = [httpx.Response(200, content=_gnw()), httpx.Response(200, content=EMPTY),
               httpx.Response(200, content=EMPTY)]  # fmt: skip
    reader = p.FeedReader(transport=httpx.MockTransport(lambda r: answers.pop(0)))
    assert await reader.read("press_x", "https://wire.test/rss", NOW)
    assert await reader.read("press_x", "https://wire.test/rss", NOW + timedelta(hours=47)) == []
    with pytest.raises(p.FeedError, match="stale"):
        await reader.read("press_x", "https://wire.test/rss", NOW + timedelta(hours=49))
    await reader.aclose()


async def test_an_empty_feed_with_no_release_ever_seen_is_an_error() -> None:
    # A misconfigured URL or a retired category must not pass as a quiet feed.
    reader = p.FeedReader(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=EMPTY))
    )
    with pytest.raises(p.FeedError, match="empty feed"):
        await reader.read("press_x", "https://wire.test/rss", NOW)
    await reader.aclose()


async def test_the_newest_stored_release_survives_a_restart() -> None:
    # After a restart the reader starts from the newest stored release, so a feed that was
    # already frozen (empty, or stuck on 304) still goes stale.
    answers = [httpx.Response(200, content=EMPTY), httpx.Response(304)]
    reader = p.FeedReader(transport=httpx.MockTransport(lambda r: answers.pop(0)))
    reader.seed_newest("press_x", NOW - timedelta(hours=50))
    reader.seed_newest("press_x", None)  # nothing stored for it: keeps what it has
    with pytest.raises(p.FeedError, match="stale"):
        await reader.read("press_x", "https://wire.test/rss", NOW)
    with pytest.raises(p.FeedError, match="stale"):
        await reader.read("press_x", "https://wire.test/rss", NOW)
    fresh = p.FeedReader(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=EMPTY))
    )
    fresh.seed_newest("press_x", NOW - timedelta(hours=2))
    assert await fresh.read("press_x", "https://wire.test/rss", NOW) == []
    await reader.aclose()
    await fresh.aclose()


def test_entries_without_id_or_link_are_a_broken_feed() -> None:
    doc = b'<?xml version="1.0"?><rss version="2.0"><channel><item><title>T</title></item>'
    doc += b"</channel></rss>"
    with pytest.raises(p.FeedError, match="no readable entries"):
        p.parse_feed("press_x", doc, NOW)
