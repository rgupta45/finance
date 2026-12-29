"""Finnhub: company news and the free earnings calendar (C1, D-133, D-144).

The key travels in the `X-Finnhub-Token` header, never in the URL. Finnhub also accepts
`?token=`, but a URL ends up in exception text, tracebacks and access logs; a header doesn't.
Error messages raised here carry the path and status only, and any echo of the key in a
response body is masked.

Free plan: 60 calls a minute. The news poll spends at most `finnhub.calls_per_minute` of
them (default 50), visiting the watch list round-robin; the calendar is one call.
"""

import html
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
from pydantic import SecretStr

from finance.core.settings import REGISTRY, Scope, SettingDef
from finance.ingest.base import EventKind, NormalizedEvent, RawItem
from finance.ingest.loops import SourceError
from finance.ingest.normalize import extract_numbers

log = logging.getLogger(__name__)

BASE_URL = "https://finnhub.io/api/v1"
TIMEOUT_S = 15.0
NEWS_SOURCE = "finnhub_news"
EARNINGS_SOURCE = "finnhub_earnings"
MAX_AGE = timedelta(hours=24)  # older items are history, not news (same as Alpaca's catch-up)
_TAGS = re.compile(r"<[^>]+>")

_INSTALLATION: frozenset[Scope] = frozenset({"installation"})
CALLS_PER_MINUTE = REGISTRY.register(
    SettingDef(
        "finnhub.calls_per_minute",
        int,
        50,
        _INSTALLATION,
        "Finnhub news calls per minute, across the watch list (the free plan allows 60).",
    )
)
CALENDAR_DAYS_AHEAD = REGISTRY.register(
    SettingDef(
        "finnhub.calendar_days_ahead",
        int,
        60,
        _INSTALLATION,
        "How far ahead the earnings calendar is read (D-132, D-133).",
    )
)


class FinnhubError(SourceError):
    """A failed Finnhub call. The message never includes the key."""


class FinnhubRateLimited(FinnhubError):
    pass


def finnhub_symbol(ticker: str) -> str:
    """Finnhub writes share classes with a dot (BRK.B); SEC lists use a dash (BRK-B)."""
    return ticker.strip().upper().replace("-", ".")


def from_finnhub_symbol(symbol: str) -> str:
    return symbol.strip().upper().replace(".", "-")


class FinnhubClient:
    def __init__(
        self,
        key: SecretStr,
        *,
        base_url: str = BASE_URL,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._key = key
        self._client = httpx.AsyncClient(
            base_url=base_url,
            headers={"X-Finnhub-Token": key.get_secret_value()},
            timeout=TIMEOUT_S,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    def _safe(self, text: str) -> str:
        secret = self._key.get_secret_value()
        return text.replace(secret, "***") if secret else text

    async def _get(self, path: str, params: dict[str, Any]) -> Any:
        try:
            response = await self._client.get(path, params=params)
        except httpx.HTTPError as exc:
            raise FinnhubError(f"{path}: {type(exc).__name__}") from None
        if response.status_code == 429:
            raise FinnhubRateLimited(f"{path}: rate limited")
        if response.status_code >= 400:
            raise FinnhubError(
                f"{path}: HTTP {response.status_code} {self._safe(response.text[:200])}"
            )
        try:
            return response.json()
        except ValueError:
            raise FinnhubError(f"{path}: not JSON") from None

    async def company_news(self, symbol: str, start: date, end: date) -> list[dict[str, Any]]:
        body = await self._get(
            "/company-news",
            {"symbol": finnhub_symbol(symbol), "from": start.isoformat(), "to": end.isoformat()},
        )
        if not isinstance(body, list):
            raise FinnhubError("/company-news: unexpected answer")
        return [p for p in body if isinstance(p, dict)]

    async def earnings_calendar(self, start: date, end: date) -> list[dict[str, Any]]:
        body = await self._get(
            "/calendar/earnings", {"from": start.isoformat(), "to": end.isoformat()}
        )
        items = body.get("earningsCalendar") if isinstance(body, dict) else None
        if not isinstance(items, list):
            raise FinnhubError("/calendar/earnings: unexpected answer")
        return [p for p in items if isinstance(p, dict)]


# --- company news ------------------------------------------------------------------------


def _published(value: Any) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return None
    return datetime.fromtimestamp(value, tz=UTC)


def merge_by_id(payloads: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """One payload per Finnhub id. The same article comes back once per symbol asked about,
    each copy naming only that symbol in `related`; the merged copy names them all."""
    out: dict[str, dict[str, Any]] = {}
    for p in payloads:
        if p.get("id") is None:
            continue
        key = str(p["id"])
        related = {s.strip() for s in str(p.get("related") or "").split(",") if s.strip()}
        if key in out:
            have = {s for s in str(out[key].get("related") or "").split(",") if s}
            out[key] = {**out[key], "related": ",".join(sorted(have | related))}
        else:
            out[key] = {**p, "related": ",".join(sorted(related))}
    return list(out.values())


def normalize_news(item: RawItem) -> list[NormalizedEvent]:
    """One Finnhub company-news object -> one event. Pure."""
    p = item.payload
    if p.get("id") is None or not (p.get("headline") or p.get("summary")):
        return []
    title = html.unescape(str(p.get("headline") or "")).strip() or None
    body = " ".join(html.unescape(_TAGS.sub(" ", str(p.get("summary") or ""))).split())
    published = _published(p.get("datetime"))
    if published is not None and published > item.received_at:
        published = item.received_at  # clock skew: never "published in the future"
    tickers = [from_finnhub_symbol(s) for s in str(p.get("related") or "").split(",") if s.strip()]
    return [
        NormalizedEvent(
            source=NEWS_SOURCE,
            source_item_id=str(p["id"]),
            kind=EventKind.NEWS,
            published_at=published,
            received_at=item.received_at,
            title=title,
            body=body or None,
            url=str(p["url"]) if p.get("url") else None,
            numbers=extract_numbers(f"{title or ''}\n{body}"),
            tickers=tickers,
            raw=dict(p),
        )
    ]


def recent(payloads: Sequence[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
    """Drop items older than MAX_AGE: Finnhub filters by whole days only."""
    out = []
    for p in payloads:
        published = _published(p.get("datetime"))
        if published is None or now - published <= MAX_AGE:
            out.append(p)
    return out


@dataclass
class RoundRobin:
    """Which symbols to ask about this minute, so every one comes round within the budget.

    With n symbols and a budget of b calls a minute, each symbol is visited every
    ceil(n / b) minutes. A changed list keeps the position, so nobody is starved.
    """

    position: int = 0
    _last: list[str] = field(default_factory=list)

    def next(self, symbols: Sequence[str], budget: int) -> list[str]:
        ordered = sorted(set(symbols))
        if not ordered or budget <= 0:
            return []
        if ordered != self._last:
            self._last = ordered
            self.position %= len(ordered)
        take = min(budget, len(ordered))
        picked = [ordered[(self.position + i) % len(ordered)] for i in range(take)]
        self.position = (self.position + take) % len(ordered)
        return picked

    def give_back(self, count: int) -> None:
        """Hand the last `count` picked symbols back, so they come first next time."""
        if self._last and count > 0:
            self.position = (self.position - min(count, len(self._last))) % len(self._last)


def news_window(now: datetime) -> tuple[date, date]:
    """Finnhub's `from`/`to` are whole UTC days: yesterday and today cover the last 24 h."""
    today = now.astimezone(UTC).date()
    return today - timedelta(days=1), today
