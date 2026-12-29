"""EDGAR latest-filings feed: parsing, grouping, events, paging and the poll cursor."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import pytest

from finance.ingest.adapters import edgar_latest as e
from finance.ingest.base import EventKind, NormalizedEvent

NOW = datetime(2026, 12, 29, 16, 0, tzinfo=UTC)  # 11:00 New York, a Tuesday


def _entry(
    form: str,
    name: str,
    cik: str,
    role: str,
    acc: str,
    updated: str = "2026-12-29T10:58:00-05:00",
    items: Sequence[str] = (),
) -> str:
    lines = "".join(f"&lt;br&gt;{i}\n" for i in items)
    folder = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}"
    href = f"{folder}/{acc}-index.htm"
    return f"""<entry>
<title>{form} - {name} ({cik}) ({role})</title>
<link rel="alternate" type="text/html" href="{href}"/>
<summary type="html">
 &lt;b&gt;Filed:&lt;/b&gt; 2026-12-29 &lt;b&gt;AccNo:&lt;/b&gt; {acc} &lt;b&gt;Size:&lt;/b&gt; 12 KB
{lines}</summary>
<updated>{updated}</updated>
<category scheme="https://www.sec.gov/" label="form type" term="{form}"/>
<id>urn:tag:sec.gov,2008:accession-number={acc}</id>
</entry>"""


def _feed(*entries: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="ISO-8859-1" ?>\n'
        '<feed xmlns="http://www.w3.org/2005/Atom">\n<title>Latest Filings</title>\n'
        + "\n".join(entries)
        + "\n</feed>"
    ).encode("iso-8859-1")


EIGHT_K = _entry(
    "8-K",
    "Acme Widgets, Inc.",
    "0000123456",
    "Filer",
    "0000123456-26-000001",
    items=[
        "Item 2.02: Results of Operations and Financial Condition",
        "Item 9.01: Financial Statements and Exhibits",
    ],
)
FORM4_REPORTER = _entry("4", "Doe Jane", "0001999999", "Reporting", "0001999999-26-000002")
FORM4_ISSUER = _entry("4", "Acme Widgets, Inc.", "0000123456", "Issuer", "0001999999-26-000002")


def test_parse_reads_form_party_time_link_and_items() -> None:
    (entry,) = e.parse_feed(_feed(EIGHT_K))
    assert entry.form == "8-K"
    assert entry.party == e.Party("0000123456", "Acme Widgets, Inc.", "Filer")
    assert entry.accession == "0000123456-26-000001"
    assert entry.accepted_at == datetime(2026, 12, 29, 15, 58, tzinfo=UTC)
    assert entry.url is not None and entry.url.endswith("0000123456-26-000001-index.htm")
    assert entry.items == (
        ("2.02", "Results of Operations and Financial Condition"),
        ("9.01", "Financial Statements and Exhibits"),
    )


def test_bad_entries_are_skipped_not_fatal() -> None:
    bad = "<entry><title>no pattern here</title><updated>x</updated></entry>"
    assert len(e.parse_feed(_feed(bad, EIGHT_K))) == 1


def test_one_filing_per_accession_subject_first() -> None:
    (filing,) = e.group_filings(e.parse_feed(_feed(FORM4_REPORTER, FORM4_ISSUER)))
    assert [p.role for p in filing.parties] == ["Issuer", "Reporting"]
    assert filing.ciks == ["0000123456"]  # the issuer, not the insider who reported
    ev = e.normalize_filing(filing, NOW)
    assert ev.title == "Acme Widgets, Inc. filed 4"
    assert "Doe Jane (Reporting)" in (ev.body or "")


def test_filing_event_shape() -> None:
    (filing,) = e.group_filings(e.parse_feed(_feed(EIGHT_K)))
    ev = e.normalize_filing(filing, NOW)
    assert ev.kind is EventKind.FILING
    assert ev.source == "sec_edgar" and ev.source_item_id == "0000123456-26-000001"
    assert ev.ciks == ["0000123456"]
    assert ev.entities == ["SEC:0000123456-26-000001"]
    assert ev.published_at == datetime(2026, 12, 29, 15, 58, tzinfo=UTC)
    assert "2.02 Results of Operations" in (ev.body or "")
    assert "Inc.." not in (ev.body or "")
    first_item = {"item": "2.02", "title": "Results of Operations and Financial Condition"}
    assert ev.raw["items"][0] == first_item


def test_accepted_in_the_future_is_clamped() -> None:
    late = _entry(
        "8-K", "X Corp", "0000000001", "Filer", "1-26-1", updated="2026-12-29T12:00:00-05:00"
    )
    (filing,) = e.group_filings(e.parse_feed(_feed(late)))
    assert e.normalize_filing(filing, NOW).published_at == NOW


@pytest.mark.parametrize(
    ("moment", "due"),
    [
        (datetime(2026, 12, 29, 16, 3, tzinfo=UTC), True),  # 11:03 New York, weekday
        (datetime(2026, 12, 30, 4, 3, tzinfo=UTC), False),  # 23:03, off hours
        (datetime(2026, 12, 30, 4, 10, tzinfo=UTC), True),  # off hours, a 10-minute mark
        (datetime(2027, 1, 2, 16, 3, tzinfo=UTC), False),  # Saturday
    ],
)
def test_poll_due(moment: datetime, due: bool) -> None:
    assert e.poll_due(moment) is due


def test_cursor() -> None:
    c = e.FeedCursor()
    assert c.start(NOW) == NOW - timedelta(hours=1)
    c.resume_from = NOW - timedelta(minutes=30)
    assert c.start(NOW) == NOW - timedelta(minutes=60)  # 30 minutes of resume overlap
    c.resume_from = NOW - timedelta(days=3)
    assert c.start(NOW) == NOW - timedelta(hours=24)
    c.polled_at = NOW - timedelta(minutes=1)
    assert c.start(NOW) == NOW - timedelta(minutes=6)


class _Feed:
    """Pages of entries, newest first, as the SEC serves them."""

    def __init__(self, entries: list[str]) -> None:
        self.entries = entries
        self.urls: list[str] = []

    async def fetch(self, url: str) -> bytes:
        self.urls.append(url)
        start = int(url.split("start=")[1].split("&")[0])
        return _feed(*self.entries[start : start + e.PAGE_SIZE])


class _Sink:
    def __init__(self, fail: bool = False) -> None:
        self.events: list[NormalizedEvent] = []
        self.fail = fail

    async def ingest(self, events: Sequence[NormalizedEvent]) -> set[str]:
        self.events.extend(events)
        return set() if self.fail else {ev.source_item_id for ev in events}


def _minute(i: int) -> str:
    t = datetime(2026, 12, 29, 10, 59, 0) - timedelta(seconds=10 * i)
    return t.strftime("%Y-%m-%dT%H:%M:%S-05:00")


async def test_poll_keeps_only_watched_and_skips_seen() -> None:
    feed = _Feed([EIGHT_K, FORM4_REPORTER, FORM4_ISSUER])
    sink = _Sink()
    poller = e.EdgarPoller(fetch=feed.fetch, ingest=sink.ingest)
    result = await poller.poll({"0000123456"}, NOW)
    assert (result.fetched, result.stored, result.complete) == (2, 2, True)
    assert {ev.source_item_id for ev in sink.events} == {
        "0000123456-26-000001",
        "0001999999-26-000002",
    }
    again = await poller.poll({"0000123456"}, NOW + timedelta(minutes=1))
    assert (again.fetched, again.stored) == (0, 0)  # all seen
    other = await e.EdgarPoller(fetch=feed.fetch, ingest=sink.ingest).poll({"0000000099"}, NOW)
    assert other.stored == 0


async def test_poll_pages_back_to_the_cursor_and_flags_a_gap() -> None:
    many = [
        _entry("4", f"Filer {i}", f"{i:010d}", "Filer", f"{i:010d}-26-000001", updated=_minute(i))
        for i in range(250)
    ]
    feed = _Feed(many)
    poller = e.EdgarPoller(fetch=feed.fetch, ingest=_Sink().ingest)
    poller.cursor.polled_at = NOW - timedelta(minutes=1)  # 10:59, minus 5 min overlap: 10:54
    result = await poller.poll(set(), NOW)
    # 10:54 is 30 entries back: the first page reaches it.
    assert len(feed.urls) == 1 and result.complete
    deep = e.EdgarPoller(fetch=_Feed(many).fetch, ingest=_Sink().ingest, max_pages=2)
    deep.cursor.polled_at = NOW - timedelta(hours=2)
    gap = await deep.poll(set(), NOW)
    assert not gap.complete and gap.fetched == 200


async def test_a_failed_store_is_read_again() -> None:
    feed = _Feed([EIGHT_K])
    sink = _Sink(fail=True)
    poller = e.EdgarPoller(fetch=feed.fetch, ingest=sink.ingest)
    first = await poller.poll({"0000123456"}, NOW)
    assert first.failed and poller.cursor.polled_at is None
    sink.fail = False
    second = await poller.poll({"0000123456"}, NOW)
    assert not second.failed and second.stored == 1


def test_a_skipped_entry_does_not_end_paging() -> None:
    bad = "<entry><title>no pattern here</title><updated>x</updated></entry>"
    entries, raw = e.parse_page(_feed(bad, EIGHT_K))
    assert len(entries) == 1 and raw == 2


async def test_a_full_page_with_a_bad_entry_reads_the_next_page() -> None:
    bad = "<entry><title>no pattern here</title><updated>x</updated></entry>"
    many = [bad] + [
        _entry("4", f"Filer {i}", f"{i:010d}", "Filer", f"{i:010d}-26-000001", updated=_minute(i))
        for i in range(1, 150)
    ]
    feed = _Feed(many)
    poller = e.EdgarPoller(fetch=feed.fetch, ingest=_Sink().ingest)
    poller.cursor.polled_at = NOW - timedelta(hours=1)
    await poller.poll(set(), NOW)
    assert len(feed.urls) == 2


async def test_a_filing_that_keeps_failing_is_given_up() -> None:
    sink = _Sink(fail=True)
    poller = e.EdgarPoller(fetch=_Feed([EIGHT_K]).fetch, ingest=sink.ingest)
    results = [await poller.poll({"0000123456"}, NOW) for _ in range(3)]
    assert [r.failed for r in results] == [True, True, False]
    assert results[-1].given_up == ["0000123456-26-000001"]
    assert poller.cursor.polled_at is not None  # the poll moves on
    assert (await poller.poll({"0000123456"}, NOW)).fetched == 0


async def test_a_watched_holder_filing_about_another_company_is_not_stored() -> None:
    sink = _Sink()
    poller = e.EdgarPoller(fetch=_Feed([FORM4_REPORTER, FORM4_ISSUER]).fetch, ingest=sink.ingest)
    result = await poller.poll({"0001999999"}, NOW)  # watches the reporter, not the issuer
    assert result.stored == 0 and sink.events == []
