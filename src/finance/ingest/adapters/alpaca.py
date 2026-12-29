"""Alpaca market-data REST client: news and daily bars (C1, D-108, D-142).

Plain httpx rather than alpaca-py: we need two GET endpoints and one websocket, all async,
and our own reconnect and health rules; alpaca-py's REST client is synchronous (requests)
and its stream runs its own event loop.

Keys go in headers only, never in URLs, so no log line can carry them.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

import httpx
from pydantic import SecretStr

from finance.core.settings import REGISTRY, Scope, SettingDef
from finance.ingest.normalize import canonical_ticker

DATA_URL = "https://data.alpaca.markets"
NEWS_STREAM_URL = "wss://stream.data.alpaca.markets/v1beta1/news"
TIMEOUT_S = 15.0
NEWS_PAGE_LIMIT = 50  # the endpoint's maximum
NEWS_MAX_PAGES = 100  # per group of symbols: 5,000 items, far beyond a day of news
SYMBOLS_PER_CALL = 50  # keeps the query string short

_INSTALLATION: frozenset[Scope] = frozenset({"installation"})
BARS_FEED = REGISTRY.register(
    SettingDef(
        "alpaca.bars_feed",
        Literal["iex", "sip"],
        "iex",
        _INSTALLATION,
        "Alpaca price feed: 'iex' on the free plan; 'sip' (all exchanges) needs a paid plan.",
    )
)
STREAM_MAX_SYMBOLS = REGISTRY.register(
    SettingDef(
        "alpaca.news_stream_max_symbols",
        int,
        30,
        _INSTALLATION,
        "How many watched stocks get the live news stream; the rest are polled (D-108).",
    )
)


class AlpacaError(Exception):
    """A failed Alpaca call. The message never includes keys."""


class AlpacaRateLimited(AlpacaError):
    pass


@dataclass(frozen=True)
class Credentials:
    key: SecretStr
    secret: SecretStr

    def headers(self) -> dict[str, str]:
        return {
            "APCA-API-KEY-ID": self.key.get_secret_value(),
            "APCA-API-SECRET-KEY": self.secret.get_secret_value(),
        }

    def auth_message(self) -> dict[str, str]:
        return {
            "action": "auth",
            "key": self.key.get_secret_value(),
            "secret": self.secret.get_secret_value(),
        }


def alpaca_symbol(ticker: str) -> str:
    """Alpaca writes share classes with a dot (BRK.B), our stored form too."""
    return canonical_ticker(ticker)


def from_alpaca_symbol(symbol: str) -> str:
    """Alpaca's symbol in the form ref.listing stores (BRK.B stays BRK.B)."""
    return canonical_ticker(symbol)


def chunks(items: Sequence[str], size: int) -> list[list[str]]:
    return [list(items[i : i + size]) for i in range(0, len(items), size)]


def iso(ts: datetime) -> str:
    return ts.isoformat().replace("+00:00", "Z")


class AlpacaClient:
    def __init__(
        self,
        creds: Credentials,
        *,
        base_url: str = DATA_URL,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url, headers=creds.headers(), timeout=TIMEOUT_S, transport=transport
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        try:
            response = await self._client.get(path, params=params)
        except httpx.HTTPError as exc:
            raise AlpacaError(f"{path}: {type(exc).__name__}") from None
        if response.status_code == 429:
            raise AlpacaRateLimited(f"{path}: rate limited")
        if response.status_code >= 400:
            # Alpaca's error bodies are short JSON messages, without keys.
            raise AlpacaError(f"{path}: HTTP {response.status_code} {response.text[:200]}")
        body: dict[str, Any] = response.json()
        return body

    async def news(
        self, symbols: Sequence[str], start: datetime, *, max_pages: int = NEWS_MAX_PAGES
    ) -> list[dict[str, Any]]:
        """All news for these symbols since `start`, following every page.

        Raises rather than return a partial window: the caller moves its cursor only after
        a complete read, so nothing is skipped.
        """
        out: list[dict[str, Any]] = []
        for group in chunks(list(symbols), SYMBOLS_PER_CALL):
            token: str | None = None
            for page in range(max_pages + 1):
                if page == max_pages:
                    raise AlpacaError(f"/v1beta1/news: more than {max_pages} pages")
                params: dict[str, Any] = {
                    "symbols": ",".join(group),
                    "start": iso(start),
                    "sort": "desc",
                    "limit": NEWS_PAGE_LIMIT,
                    "include_content": "false",
                }
                if token:
                    params["page_token"] = token
                body = await self._get("/v1beta1/news", params)
                out.extend(body.get("news") or [])
                token = body.get("next_page_token")
                if not token:
                    break
        return out

    async def daily_bars(
        self, symbols: Sequence[str], start: datetime, end: datetime, feed: str
    ) -> dict[str, list[dict[str, Any]]]:
        """Daily bars per symbol between `start` and `end`, unadjusted."""
        out: dict[str, list[dict[str, Any]]] = {}
        for group in chunks(list(symbols), SYMBOLS_PER_CALL):
            token: str | None = None
            while True:
                params: dict[str, Any] = {
                    "symbols": ",".join(group),
                    "timeframe": "1Day",
                    "start": iso(start),
                    "end": iso(end),
                    "feed": feed,
                    "adjustment": "raw",
                    "limit": 10000,
                }
                if token:
                    params["page_token"] = token
                body = await self._get("/v2/stocks/bars", params)
                for symbol, bars in (body.get("bars") or {}).items():
                    out.setdefault(symbol, []).extend(bars or [])
                token = body.get("next_page_token")
                if not token:
                    break
        return out
