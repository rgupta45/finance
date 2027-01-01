"""SEC company ticker list: who is listed where (C1 identifiers, C2 company master).

Source: https://www.sec.gov/files/company_tickers_exchange.json, one file, refreshed by the
SEC daily. Shape: {"fields": ["cik", "name", "ticker", "exchange"], "data": [[...], ...]}.

- The SEC requires a User-Agent naming a contact email on every request (C1 section 8).
  It comes from the `sec_contact_email` secret and is never logged.
- The SEC allows 10 requests per second; `SecClient` spaces requests at least 0.1 s apart.
- Exchanges are mapped to ISO 10383 MIC codes. OTC and unnamed exchanges are skipped
  (D-141): they're not tradable at the owner's brokers through this system, and their
  names add many ambiguous aliases.
- Tickers use the dot form for share classes ("BRK.B"), as Alpaca and news cashtags do;
  the SEC writes "BRK-B".

Funds (D-147) come from a second file, https://www.sec.gov/files/company_tickers_mf.json:
{"fields": ["cik", "seriesId", "classId", "symbol"], "data": [...]}, about 28,700 mutual
fund and ETF share classes. It has no names and no exchanges, and the CIK is the trust's,
shared by many funds, so a fund is identified by its series id (S000...). It is read only
when someone watches a ticker the company list doesn't have.
"""

import asyncio
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import httpx

from finance.core.errors import ConfigError
from finance.ingest.normalize import canonical_ticker, normalize_text

URL = "https://www.sec.gov/files/company_tickers_exchange.json"
FUNDS_URL = "https://www.sec.gov/files/company_tickers_mf.json"
TIMEOUT_S = 30.0
MIN_INTERVAL_S = 0.1  # SEC fair-access limit: 10 requests per second

# SEC exchange name -> MIC. Anything else (OTC, blank) is skipped and counted.
EXCHANGE_MIC: dict[str, str] = {
    "Nasdaq": "XNAS",
    "NYSE": "XNYS",
    "CBOE": "BATS",  # Cboe BZX, where the SEC's "CBOE" listings (mostly ETFs) trade
}

# Trailing words that only say what kind of legal entity it is.
_LEGAL_SUFFIXES = {
    "inc", "incorporated", "corp", "corporation", "co", "company", "companies", "ltd",
    "limited", "plc", "llc", "lp", "l", "p", "sa", "ag", "nv", "se", "spa", "holdings",
    "holding", "com", "the", "trust", "fund", "etf", "class", "a", "b", "c",
}  # fmt: skip
# SEC state-of-incorporation tags such as "/DE/" or "/MD".
_STATE_TAG = re.compile(r"/[A-Za-z]{2,3}/?")

FULL_NAME_CONFIDENCE = 1.0
MULTI_WORD_CONFIDENCE = 0.95
SINGLE_WORD_CONFIDENCE = 0.8  # "apple", "target": often an ordinary word, so review (D-027)
SHORT_WORD_CONFIDENCE = 0.5  # 4 letters or fewer: "visa", "gap", "meta"
SHORT_WORD_LEN = 4


@dataclass(frozen=True)
class SecListing:
    cik: str  # 10 digits, zero-padded
    name: str
    ticker: str
    mic: str


@dataclass(frozen=True)
class ParseResult:
    listings: list[SecListing]
    skipped_exchange: int  # OTC, blank or unknown exchange
    skipped_invalid: int  # malformed rows


@dataclass(frozen=True)
class SecFund:
    trust_cik: str  # 10 digits; the registrant, shared by every fund in the trust
    series_id: str  # S000..., the fund
    class_id: str  # C000..., the share class this ticker trades as
    ticker: str


_SERIES = re.compile(r"^S\d{9}$")
_CLASS = re.compile(r"^C\d{9}$")


def normalize_ticker(ticker: str) -> str:
    return canonical_ticker(ticker)


def cik10(value: object) -> str:
    digits = str(value).strip()
    if not digits.isdigit():
        raise ValueError("CIK must be digits")
    return digits.lstrip("0").zfill(10)


def parse(payload: dict[str, Any], mic_map: dict[str, str] | None = None) -> ParseResult:
    """Rows on mapped exchanges, first occurrence of each (MIC, ticker) wins."""
    mic_map = EXCHANGE_MIC if mic_map is None else mic_map
    fields = payload.get("fields")
    rows = payload.get("data")
    if not isinstance(fields, list) or not isinstance(rows, list):
        raise ValueError("unexpected SEC ticker file shape")
    try:
        i_cik, i_name, i_ticker, i_exch = (
            fields.index(f) for f in ("cik", "name", "ticker", "exchange")
        )
    except ValueError:
        raise ValueError("SEC ticker file is missing a field") from None
    out: list[SecListing] = []
    seen: set[tuple[str, str]] = set()
    skipped_exchange = skipped_invalid = 0
    for row in rows:
        try:
            exchange = row[i_exch]
            mic = mic_map.get(exchange) if isinstance(exchange, str) else None
            if mic is None:
                skipped_exchange += 1
                continue
            ticker = normalize_ticker(str(row[i_ticker]))
            name = str(row[i_name]).strip()
            if not ticker or not name:
                raise ValueError("empty ticker or name")
            listing = SecListing(cik10(row[i_cik]), name, ticker, mic)
        except (IndexError, TypeError, ValueError):
            skipped_invalid += 1
            continue
        if (mic, ticker) in seen:
            continue
        seen.add((mic, ticker))
        out.append(listing)
    return ParseResult(out, skipped_exchange, skipped_invalid)


def parse_funds(payload: dict[str, Any]) -> dict[str, SecFund]:
    """Ticker -> fund share class. Malformed rows are skipped; the first row of a ticker wins."""
    fields = payload.get("fields")
    rows = payload.get("data")
    if not isinstance(fields, list) or not isinstance(rows, list):
        raise ValueError("unexpected SEC fund file shape")
    try:
        i_cik, i_series, i_class, i_ticker = (
            fields.index(f) for f in ("cik", "seriesId", "classId", "symbol")
        )
    except ValueError:
        raise ValueError("SEC fund file is missing a field") from None
    out: dict[str, SecFund] = {}
    for row in rows:
        try:
            ticker = normalize_ticker(str(row[i_ticker]))
            series, class_ = str(row[i_series]), str(row[i_class])
            if not ticker or not _SERIES.match(series) or not _CLASS.match(class_):
                continue
            fund = SecFund(cik10(row[i_cik]), series, class_, ticker)
        except (IndexError, TypeError, ValueError):
            continue
        out.setdefault(ticker, fund)
    return out


def _strip_suffixes(words: list[str]) -> list[str]:
    while len(words) > 1 and words[-1] in _LEGAL_SUFFIXES:
        words = words[:-1]
    while len(words) > 1 and words[0] == "the":
        words = words[1:]
    return words


def alias_variants(name: str) -> dict[str, float]:
    """Normalized names to match in news, with how much a match on each can be trusted."""
    full = normalize_text(_STATE_TAG.sub(" ", name))
    if not full:
        return {}
    out = {full: FULL_NAME_CONFIDENCE}
    words = _strip_suffixes(full.split(" "))
    short = " ".join(words)
    if short != full and short not in _LEGAL_SUFFIXES:
        if len(words) > 1:
            out[short] = MULTI_WORD_CONFIDENCE
        elif len(short) <= SHORT_WORD_LEN:
            out[short] = SHORT_WORD_CONFIDENCE
        else:
            out[short] = SINGLE_WORD_CONFIDENCE
    if len(full.split(" ")) == 1:
        # The full name itself is one word ("NVIDIA"): as ambiguous as any single word.
        out[full] = SHORT_WORD_CONFIDENCE if len(full) <= SHORT_WORD_LEN else SINGLE_WORD_CONFIDENCE
    return out


def user_agent(contact_email: str | None) -> str:
    if not contact_email or "@" not in contact_email:
        raise ConfigError("SEC_CONTACT_EMAIL must be set: the SEC requires a contact email")
    return f"finance-platform {contact_email.strip()}"


class SecClient:
    """HTTP access to sec.gov at no more than 10 requests per second."""

    def __init__(
        self, contact_email: str | None, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._headers = {"User-Agent": user_agent(contact_email), "Accept-Encoding": "gzip"}
        self._transport = transport
        self._last = 0.0
        self._lock = asyncio.Lock()

    async def _get(self, url: str) -> httpx.Response:
        async with self._lock:
            wait = self._last + MIN_INTERVAL_S - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()
        async with httpx.AsyncClient(
            headers=self._headers, timeout=TIMEOUT_S, transport=self._transport
        ) as client:
            response = await client.get(url)
        response.raise_for_status()
        return response

    async def get_json(self, url: str) -> Any:
        return (await self._get(url)).json()

    async def get_bytes(self, url: str) -> bytes:
        """The raw body (feeds are XML; the parser reads their declared encoding)."""
        return (await self._get(url)).content

    async def tickers(self) -> ParseResult:
        return parse(await self.get_json(URL))

    async def funds(self) -> dict[str, SecFund]:
        return parse_funds(await self.get_json(FUNDS_URL))


def companies(listings: Iterable[SecListing]) -> dict[str, str]:
    """CIK -> name, from the first listing of each company."""
    out: dict[str, str] = {}
    for listing in listings:
        out.setdefault(listing.cik, listing.name)
    return out
