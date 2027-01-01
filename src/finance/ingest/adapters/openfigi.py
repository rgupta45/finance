"""OpenFIGI v3 mapping: US ticker -> composite and share-class FIGIs (C1 identifiers).

Lookups use the US composite (`exchCode: US`), not a venue: OpenFIGI files Nasdaq stocks
under segment MICs (XNGS, ...), so a lookup by "XNAS" finds nothing. The composite FIGI is
the one id for "this US-listed security" whatever venue trades it.

POST https://api.openfigi.com/v3/mapping with a list of jobs; the reply is a list of the
same length, each either {"data": [...]}, {"warning": ...} or {"error": ...}.

With an API key (`openfigi_key`, header X-OPENFIGI-APIKEY) the limits are 100 jobs per
request and 25 requests per 6 seconds. Requests are spaced to stay inside that, and a 429
is retried after the server's Retry-After (or an exponential wait), a few times at most.
The key is sent only in that header and never logged.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from finance.core.errors import ConfigError

URL = "https://api.openfigi.com/v3/mapping"
JOBS_PER_REQUEST = 100
MIN_INTERVAL_S = 6.0 / 25
MAX_RETRIES = 5
MAX_WAIT_S = 60.0
TIMEOUT_S = 30.0


@dataclass(frozen=True)
class FigiQuery:
    ticker: str  # dot form, "BRK.B"
    mic: str  # the listing's venue; not sent (see module docstring)


@dataclass(frozen=True)
class FigiResult:
    figi: str
    composite_figi: str | None
    share_class_figi: str | None
    name: str | None
    security_type: str | None = None  # "Common Stock", "ETP", "Open-End Fund", ...


class OpenFigiError(RuntimeError):
    pass


def job(q: FigiQuery) -> dict[str, str]:
    # OpenFIGI writes share classes with a slash: "BRK/B".
    return {
        "idType": "TICKER",
        "idValue": q.ticker.replace(".", "/"),
        "exchCode": "US",
        "marketSecDes": "Equity",
    }


def pick(item: Any) -> FigiResult | None:
    """The first result with a FIGI, or None for "no identifier found" and errors."""
    if not isinstance(item, dict):
        return None
    for d in item.get("data") or []:
        if isinstance(d, dict) and isinstance(d.get("figi"), str):
            return FigiResult(
                figi=d["figi"],
                composite_figi=d.get("compositeFIGI") or None,
                share_class_figi=d.get("shareClassFIGI") or None,
                name=d.get("name") or None,
                security_type=d.get("securityType") or None,
            )
    return None


def _retry_after(response: httpx.Response, attempt: int) -> float:
    for header in ("retry-after", "ratelimit-reset"):
        value = response.headers.get(header)
        if value:
            try:
                return min(MAX_WAIT_S, max(0.0, float(value)))
            except ValueError:
                pass
    return min(MAX_WAIT_S, 2.0**attempt)


class OpenFigiClient:
    def __init__(
        self,
        api_key: str | None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if not api_key:
            raise ConfigError("OPENFIGI_KEY must be set for OpenFIGI mapping")
        self._headers = {"X-OPENFIGI-APIKEY": api_key, "Content-Type": "application/json"}
        self._transport = transport
        self._sleep = sleep
        self._last = 0.0

    async def _post(self, client: httpx.AsyncClient, body: list[dict[str, str]]) -> list[Any]:
        for attempt in range(MAX_RETRIES + 1):
            wait = self._last + MIN_INTERVAL_S - time.monotonic()
            if wait > 0:
                await self._sleep(wait)
            self._last = time.monotonic()
            response = await client.post(URL, json=body)
            if response.status_code == 429 and attempt < MAX_RETRIES:
                await self._sleep(_retry_after(response, attempt))
                continue
            if response.status_code != 200:
                raise OpenFigiError(f"OpenFIGI answered HTTP {response.status_code}")
            result = response.json()
            if not isinstance(result, list) or len(result) != len(body):
                raise OpenFigiError("OpenFIGI reply doesn't match the request")
            return result
        raise OpenFigiError("OpenFIGI rate limit: gave up after retries")  # pragma: no cover

    async def map(self, queries: Sequence[FigiQuery]) -> dict[FigiQuery, FigiResult | None]:
        """Look up every query, in batches. Missing identifiers map to None."""
        out: dict[FigiQuery, FigiResult | None] = {}
        async with httpx.AsyncClient(
            headers=self._headers, timeout=TIMEOUT_S, transport=self._transport
        ) as client:
            for start in range(0, len(queries), JOBS_PER_REQUEST):
                batch = list(queries[start : start + JOBS_PER_REQUEST])
                items = await self._post(client, [job(q) for q in batch])
                out.update({q: pick(item) for q, item in zip(batch, items, strict=True)})
        return out
