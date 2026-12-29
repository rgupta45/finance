"""SEC EDGAR latest filings, polled every minute (C1 section 4, D-121, D-143).

Source: EDGAR's "current filings" Atom feed
(https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&output=atom), newest first,
100 entries a page, every company. One request a minute covers the whole market, so this
reads it directly through `SecClient` (the SEC User-Agent and 10 requests/second limit)
instead of asking edgartools for each watched company's filings (D-143). edgartools stays
the client for filing contents (XBRL in 1a.2, Form 4 details later).

What a feed entry looks like:
    <title>4 - Apple Inc. (0000320193) (Issuer)</title>
    <link href="https://www.sec.gov/Archives/edgar/data/320193/.../...-index.htm"/>
    <summary> <b>Filed:</b> 2026-12-28 <b>AccNo:</b> 0001...-26-000273 <b>Size:</b> 5 KB
              <br>Item 2.02: Results of Operations and Financial Condition ...</summary>
    <updated>2026-12-28T21:56:52-05:00</updated>   (acceptance time)
    <category term="4" label="form type"/>
One filing can appear more than once: a Form 4 once for the issuer and once for each
reporting person; a Schedule 13D for the subject company and the filer. Entries are
grouped by accession number into one event whose `ciks` list every party, the company the
filing is about first, so matching links it by CIK.

Only filings involving a watched company are stored. Each event names its accession number
as an entity ("SEC:<accession>"), so two different filings of one company never merge as
near-duplicates (dedupe treats differing entities as different stories).
"""

import html
import logging
import re
import xml.etree.ElementTree as ET
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta

from finance.core.calendar import NEW_YORK
from finance.ingest.base import EventKind, NormalizedEvent

log = logging.getLogger(__name__)

SOURCE = "sec_edgar"
PAGE_SIZE = 100
MAX_PAGES = 10  # 1,000 entries a poll; a busier minute is logged as a gap
FEED_URL = (
    "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=&company=&dateb="
    "&owner=include&start={start}&count={count}&output=atom"
)
_ATOM = "{http://www.w3.org/2005/Atom}"
_TITLE = re.compile(r"^(?P<form>.+?) - (?P<name>.*) \((?P<cik>\d{1,10})\) \((?P<role>[^()]+)\)$")
_ITEM = re.compile(r"Item\s+(?P<num>\d{1,2}\.\d{2})\s*:\s*(?P<text>[^<\n]+)", re.IGNORECASE)
# The parties a filing is about; the others (reporting insiders, "filed by") come after.
SUBJECT_ROLES = ("Filer", "Issuer", "Subject")
# EDGAR accepts filings 06:00-22:00 New York time on weekdays.
EDGAR_OPENS, EDGAR_CLOSES = time(6, 0), time(22, 0)
OFF_HOURS_EVERY_MIN = 10


@dataclass(frozen=True)
class Party:
    cik: str  # 10 digits
    name: str
    role: str


@dataclass(frozen=True)
class FeedEntry:
    accession: str
    form: str
    party: Party
    accepted_at: datetime
    url: str | None
    items: tuple[tuple[str, str], ...]  # 8-K items: ("2.02", "Results of Operations ...")


@dataclass(frozen=True)
class Filing:
    accession: str
    form: str
    accepted_at: datetime
    url: str | None
    parties: tuple[Party, ...]  # subjects first
    items: tuple[tuple[str, str], ...]

    @property
    def ciks(self) -> list[str]:
        return list(dict.fromkeys(p.cik for p in self.parties))

    @property
    def subject(self) -> Party:
        return self.parties[0]


def page_url(page: int) -> str:
    return FEED_URL.format(start=page * PAGE_SIZE, count=PAGE_SIZE)


def _accession(entry: ET.Element, summary: str) -> str | None:
    ident = entry.findtext(f"{_ATOM}id") or ""
    if "accession-number=" in ident:
        return ident.rsplit("=", 1)[1].strip() or None
    m = re.search(r"AccNo:\s*</b>\s*([\d-]+)", summary) or re.search(r"AccNo:\s*([\d-]+)", summary)
    return m.group(1) if m else None


def parse_feed(data: bytes) -> list[FeedEntry]:
    """Entries of one feed page, newest first. Malformed entries are skipped and logged."""
    root = ET.fromstring(data)  # noqa: S314 - see the import note
    out: list[FeedEntry] = []
    for entry in root.iter(f"{_ATOM}entry"):
        try:
            title = (entry.findtext(f"{_ATOM}title") or "").strip()
            m = _TITLE.match(title)
            summary = html.unescape(entry.findtext(f"{_ATOM}summary") or "")
            accession = _accession(entry, summary)
            updated = datetime.fromisoformat((entry.findtext(f"{_ATOM}updated") or "").strip())
            if m is None or accession is None or updated.tzinfo is None:
                raise ValueError("unexpected entry")
            category = entry.find(f"{_ATOM}category")
            form = (category.get("term") if category is not None else None) or m["form"]
            link = entry.find(f"{_ATOM}link")
            items = tuple((i["num"], " ".join(i["text"].split())) for i in _ITEM.finditer(summary))
            out.append(
                FeedEntry(
                    accession=accession,
                    form=form.strip(),
                    party=Party(m["cik"].zfill(10), m["name"].strip(), m["role"].strip()),
                    accepted_at=updated.astimezone(UTC),
                    url=link.get("href") if link is not None else None,
                    items=items,
                )
            )
        except (ValueError, TypeError):
            log.warning("EDGAR feed: skipped an entry it couldn't read")
    return out


def _role_rank(party: Party) -> int:
    return SUBJECT_ROLES.index(party.role) if party.role in SUBJECT_ROLES else len(SUBJECT_ROLES)


def group_filings(entries: Iterable[FeedEntry]) -> list[Filing]:
    """One Filing per accession number, parties de-duplicated, subjects first."""
    groups: OrderedDict[str, list[FeedEntry]] = OrderedDict()
    for e in entries:
        groups.setdefault(e.accession, []).append(e)
    out: list[Filing] = []
    for accession, group in groups.items():
        parties = sorted(dict.fromkeys(e.party for e in group), key=_role_rank)  # stable
        first = group[0]
        out.append(
            Filing(
                accession=accession,
                form=first.form,
                accepted_at=min(e.accepted_at for e in group),
                url=first.url,
                parties=tuple(parties),
                items=next((e.items for e in group if e.items), ()),
            )
        )
    return out


def normalize_filing(filing: Filing, received_at: datetime) -> NormalizedEvent:
    """A filing -> one `filing` event. Pure."""
    subject = filing.subject
    others = [p for p in filing.parties[1:] if p.cik != subject.cik]
    title = f"{subject.name} filed {filing.form}"
    lines = [f"Form {filing.form} filed with the SEC by or about {subject.name.rstrip('.')}."]
    if filing.items:
        lines.append("Items: " + "; ".join(f"{n} {t}" for n, t in filing.items) + ".")
    if others:
        lines.append("Other parties: " + "; ".join(f"{p.name} ({p.role})" for p in others) + ".")
    published = min(filing.accepted_at, received_at)  # never "published in the future"
    return NormalizedEvent(
        source=SOURCE,
        source_item_id=filing.accession,
        kind=EventKind.FILING,
        published_at=published,
        received_at=received_at,
        title=title,
        body=" ".join(lines),
        url=filing.url,
        entities=[f"SEC:{filing.accession}"],
        ciks=filing.ciks,
        raw={
            "accession": filing.accession,
            "form": filing.form,
            "accepted_at": filing.accepted_at.isoformat(),
            "items": [{"item": n, "title": t} for n, t in filing.items],
            "parties": [{"cik": p.cik, "name": p.name, "role": p.role} for p in filing.parties],
        },
    )


def edgar_open(now: datetime) -> bool:
    local = now.astimezone(NEW_YORK)
    return local.weekday() < 5 and EDGAR_OPENS <= local.time() < EDGAR_CLOSES


def poll_due(now: datetime) -> bool:
    """Every minute while EDGAR accepts filings, every 10 minutes otherwise."""
    return edgar_open(now) or now.astimezone(NEW_YORK).minute % OFF_HOURS_EVERY_MIN == 0


class RecentIds:
    """Accession numbers handled recently, so repeated pages cost nothing."""

    def __init__(self, capacity: int = 20_000) -> None:
        self._ids: OrderedDict[str, None] = OrderedDict()
        self._capacity = capacity

    def __contains__(self, item: object) -> bool:
        return item in self._ids

    def add(self, item: str) -> None:
        self._ids[item] = None
        self._ids.move_to_end(item)
        while len(self._ids) > self._capacity:
            self._ids.popitem(last=False)


@dataclass
class FeedCursor:
    """How far back a poll must read: to just before the last successful poll.

    At start-up, to just before the last success recorded in source health, but never more
    than `max_catchup` back (the feed is a recent window, not an archive).
    """

    resume_from: datetime | None = None
    polled_at: datetime | None = None
    overlap: timedelta = timedelta(minutes=5)
    max_catchup: timedelta = timedelta(hours=24)
    first_lookback: timedelta = timedelta(hours=1)

    def start(self, now: datetime) -> datetime:
        base = self.polled_at or self.resume_from
        begin = now - self.first_lookback if base is None else base - self.overlap
        return max(begin, now - self.max_catchup)


@dataclass
class PollResult:
    fetched: int = 0  # filings read from the feed
    stored: int = 0  # filings handed to the pipeline (watched companies, not seen before)
    complete: bool = True  # False when the feed outran MAX_PAGES (a possible gap)
    failed: bool = False  # some filings failed to store; the window is read again


Fetch = Callable[[str], Awaitable[bytes]]
Ingest = Callable[[Sequence[NormalizedEvent]], Awaitable[int]]  # returns how many went through


@dataclass
class EdgarPoller:
    """Reads the feed back to the cursor, keeps watched companies' filings, ingests them."""

    fetch: Fetch
    ingest: Ingest
    seen: RecentIds = field(default_factory=RecentIds)
    cursor: FeedCursor = field(default_factory=FeedCursor)
    max_pages: int = MAX_PAGES

    async def poll(self, watched_ciks: set[str], now: datetime) -> PollResult:
        since = self.cursor.start(now)
        entries: list[FeedEntry] = []
        complete = False
        for page in range(self.max_pages):
            batch = parse_feed(await self.fetch(page_url(page)))
            entries.extend(batch)
            if len(batch) < PAGE_SIZE or (batch and batch[-1].accepted_at < since):
                complete = True
                break
        if not complete:
            log.warning("EDGAR feed: more than %d entries since the last poll", len(entries))
        filings = [f for f in group_filings(entries) if f.accession not in self.seen]
        wanted = [f for f in filings if watched_ciks.intersection(f.ciks)]
        events = [normalize_filing(f, now) for f in wanted]
        went_through = await self.ingest(events) if events else 0
        failed = went_through < len(events)
        if not failed:
            for f in filings:
                self.seen.add(f.accession)
            self.cursor.polled_at = now
        return PollResult(len(filings), len(events), complete, failed)
