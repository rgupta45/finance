"""US trading halts from Nasdaq Trader's halts RSS (C1 section 4, D-042, D-143).

Source: https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts, the current and recent
halts, one <item> per halt with fields in the `ndaq:` namespace:
    HaltDate 12/28/2026, HaltTime 20:56:00.040 (New York), IssueSymbol, IssueName, Market,
    ReasonCode (T1, LUDP, ...), PauseThresholdPrice, ResumptionDate,
    ResumptionQuoteTime, ResumptionTradeTime (empty until trading resumes).
The feed lists halts on every US market (its `Market` field names the venue), so it also
covers NYSE listings; D-143 records that this is to be confirmed during the soak run.

Each halt is one event, and its resumption another, once the feed shows a resumption trade
time. Ids: "SYMBOL|halt date time|reason" and the same plus "|resumed date time", so a
re-halt the same day is a new event. Halts are short texts: they never merge on similarity
(dedupe's short-text rule), they have no link, and each names its own id as an entity
("HALT:<id>"), so distinct halts never merge however alike their wording.
Only halts of watched tickers are stored.
"""

import logging

# The stdlib XML parser is safe for these feeds: Python 3.13 bundles expat >= 2.6, which
# limits entity expansion ("billion laughs"), and ElementTree never fetches external entities.
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx

from finance.core.calendar import NEW_YORK, session
from finance.ingest.adapters.edgar_latest import Attempts, RecentIds
from finance.ingest.base import EventKind, NormalizedEvent
from finance.ingest.normalize import canonical_ticker

log = logging.getLogger(__name__)

SOURCE = "nasdaq_halts"
FEED_URL = "https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts"
TIMEOUT_S = 15.0
OFF_HOURS_EVERY_MIN = 10
_NS = {"ndaq": "http://www.nasdaqtrader.com/"}

# Nasdaq Trader halt and resumption codes (published on nasdaqtrader.com).
REASONS: dict[str, str] = {
    "T1": "News pending",
    "T2": "News released",
    "T3": "News and resumption times",
    "T5": "Single stock trading pause in effect",
    "T6": "Extraordinary market activity",
    "T7": "Single stock trading pause, quotation only",
    "T8": "Exchange-traded fund",
    "T12": "Additional information requested by Nasdaq",
    "H4": "Non-compliance",
    "H9": "Not current in required filings",
    "H10": "SEC trading suspension",
    "H11": "Regulatory concern",
    "O1": "Operations halt",
    "IPO1": "IPO not yet trading",
    "IPOQ": "IPO released for quotation",
    "IPOE": "IPO positioning window extension",
    "M1": "Corporate action",
    "M2": "Quotation not available",
    "LUDP": "Volatility trading pause (limit up-limit down)",
    "LUDS": "Volatility trading pause, straddle condition",
    "MWC0": "Market-wide circuit breaker, carried over from the previous day",
    "MWC1": "Market-wide circuit breaker, level 1",
    "MWC2": "Market-wide circuit breaker, level 2",
    "MWC3": "Market-wide circuit breaker, level 3",
    "MWCQ": "Market-wide circuit breaker resumption",
    "R4": "Qualification issues resolved; trading to resume",
    "R9": "Filing requirements satisfied; trading to resume",
    "C3": "Issuer news not forthcoming; trading to resume",
    "C4": "Qualifications halt ended; trading to resume",
    "C9": "Qualifications halt concluded; trading to resume",
    "C11": "Halt concluded by another regulator; trading to resume",
    "D": "Security deleted from the market",
}


def reason_text(code: str) -> str:
    return REASONS.get(code.upper(), "reason not listed")


def halt_ticker(symbol: str) -> str:
    """The form ref.listing uses: share classes with a dot (BRK.B), like the SEC refresh."""
    return canonical_ticker(symbol)


def _ny_time(day: str, clock: str) -> datetime | None:
    """ "12/28/2026" + "20:56:00.040" New York -> UTC. None if either is empty or bad."""
    day, clock = day.strip(), clock.strip()
    if not day or not clock:
        return None
    for fmt in ("%m/%d/%Y %H:%M:%S.%f", "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M"):
        try:
            naive = datetime.strptime(f"{day} {clock}", fmt)
        except ValueError:
            continue
        return naive.replace(tzinfo=NEW_YORK).astimezone(UTC)
    return None


@dataclass(frozen=True)
class Halt:
    symbol: str
    name: str
    market: str
    reason: str
    halted_at: datetime
    pause_price: str
    resumed_at: datetime | None

    @property
    def halt_id(self) -> str:
        # Symbol and start time only: if Nasdaq updates a halt's reason code in place
        # (T1 news pending -> T2 news released), it stays the same halt.
        return f"{self.symbol}|{self.halted_at.isoformat()}"

    @property
    def resume_id(self) -> str | None:
        return None if self.resumed_at is None else f"{self.halt_id}|{self.resumed_at.isoformat()}"


def parse_feed(data: bytes) -> list[Halt]:
    root = ET.fromstring(data)  # noqa: S314 - safe parser: see the comment on the import
    out: list[Halt] = []
    for item in root.iter("item"):

        def field_(name: str, item: ET.Element = item) -> str:
            return (item.findtext(f"ndaq:{name}", namespaces=_NS) or "").strip()

        symbol = field_("IssueSymbol") or (item.findtext("title") or "").strip()
        halted = _ny_time(field_("HaltDate"), field_("HaltTime"))
        if not symbol or halted is None:
            log.warning("halts feed: skipped an item it couldn't read")
            continue
        resume_day = field_("ResumptionDate") or field_("HaltDate")
        resumed = _ny_time(resume_day, field_("ResumptionTradeTime"))
        out.append(
            Halt(
                symbol=halt_ticker(symbol),
                name=field_("IssueName"),
                market=field_("Market"),
                reason=field_("ReasonCode").upper(),
                halted_at=halted,
                pause_price=field_("PauseThresholdPrice"),
                resumed_at=resumed,
            )
        )
    return out


def _clock(ts: datetime) -> str:
    local = ts.astimezone(NEW_YORK)
    return f"{local:%H:%M:%S} New York time on {local:%Y-%m-%d}"


def normalize_halt(h: Halt, received_at: datetime) -> list[NormalizedEvent]:
    """A halt -> its halt event, plus a resumption event once it has resumed. Pure."""
    who = f"{h.name} ({h.symbol}, {h.market})" if h.name else f"{h.symbol} ({h.market})"
    why = f"{h.reason}: {reason_text(h.reason)}" if h.reason else "no reason code"
    raw = {
        "symbol": h.symbol,
        "name": h.name,
        "market": h.market,
        "reason_code": h.reason,
        "reason": reason_text(h.reason) if h.reason else None,
        "halted_at": h.halted_at.isoformat(),
        "pause_threshold_price": h.pause_price or None,
        "resumed_at": h.resumed_at.isoformat() if h.resumed_at else None,
    }
    body = f"Trading in {who} was halted at {_clock(h.halted_at)}. Reason {why}."
    if h.pause_price:
        body += f" Pause threshold price {h.pause_price}."
    events = [
        NormalizedEvent(
            source=SOURCE,
            source_item_id=h.halt_id,
            kind=EventKind.HALT,
            published_at=min(h.halted_at, received_at),
            received_at=received_at,
            title=f"Trading halted: {h.symbol} ({why})",
            body=body,
            entities=[f"HALT:{h.halt_id}"],
            tickers=[h.symbol],
            raw={**raw, "event": "halt"},
        )
    ]
    # Nasdaq posts a scheduled resumption time in advance: only once that time has passed
    # has trading resumed.
    if h.resumed_at is not None and h.resume_id is not None and h.resumed_at <= received_at:
        events.append(
            NormalizedEvent(
                source=SOURCE,
                source_item_id=h.resume_id,
                kind=EventKind.HALT,
                published_at=min(h.resumed_at, received_at),
                received_at=received_at,
                title=f"Trading resumed: {h.symbol} (after {why})",
                body=f"Trading in {who} resumed at {_clock(h.resumed_at)}, after a halt "
                f"at {_clock(h.halted_at)} for {why}.",
                entities=[f"HALT:{h.resume_id}"],
                tickers=[h.symbol],
                raw={**raw, "event": "resumption"},
            )
        )
    return events


def poll_due(now: datetime) -> bool:
    """Every minute from 04:00 to 20:00 New York on trading days; every 10 minutes otherwise
    (halts for corporate actions are posted in the evening for the next day)."""
    return session(now) != "closed" or now.astimezone(NEW_YORK).minute % OFF_HOURS_EVERY_MIN == 0


async def fetch_feed(transport: httpx.AsyncBaseTransport | None = None) -> bytes:
    async with httpx.AsyncClient(
        timeout=TIMEOUT_S,
        transport=transport,
        headers={"User-Agent": "finance-platform halts poller"},
        follow_redirects=True,
    ) as client:
        response = await client.get(FEED_URL)
    response.raise_for_status()
    return response.content


# Stores events; returns the source_item_ids that went through (stored or already stored).
Ingest = Callable[[Sequence[NormalizedEvent]], Awaitable[set[str]]]


@dataclass
class HaltsPoller:
    fetch: Callable[[], Awaitable[bytes]]
    ingest: Ingest
    seen: RecentIds = field(default_factory=RecentIds)
    attempts: Attempts = field(default_factory=Attempts)

    async def poll(self, watched_tickers: set[str], now: datetime) -> tuple[int, bool]:
        """(events handed to the pipeline, whether all went through or were given up).

        An event that keeps failing is given up after a few polls, so it can't keep the
        source from reporting life.
        """
        halts = [h for h in parse_feed(await self.fetch()) if h.symbol in watched_tickers]
        events = [
            ev for h in halts for ev in normalize_halt(h, now) if ev.source_item_id not in self.seen
        ]
        went = await self.ingest(events) if events else set()
        retry, given_up = self.attempts.failed(
            ev.source_item_id for ev in events if ev.source_item_id not in went
        )
        self.attempts.succeeded(went)
        for item in given_up:
            log.error("halts: giving up on %s after repeated store failures", item)
        for ev in events:
            if ev.source_item_id not in retry:
                self.seen.add(ev.source_item_id)
        return len(events), not retry
