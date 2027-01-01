"""OpenFIGI client: request shape, batching, 429 backoff, result picking."""

import json

import httpx
import pytest

from finance.core.errors import ConfigError
from finance.ingest.adapters import openfigi as of

Q = of.FigiQuery


def _ok(request: httpx.Request) -> httpx.Response:
    jobs = json.loads(request.content)
    out: list[dict[str, object]] = []
    for j in jobs:
        if j["idValue"].startswith("NONE"):
            out.append({"warning": "No identifier found."})
        else:
            v = j["idValue"]
            out.append(
                {"data": [{"figi": f"BBG-{v}", "compositeFIGI": f"BBG-{v}",
                           "shareClassFIGI": f"SC-{v}", "name": f"{v} INC"}]}
            )  # fmt: skip
    return httpx.Response(200, json=out)


async def _no_sleep(seconds: float) -> None:
    return None


def test_job_uses_the_us_composite_and_slash_share_classes() -> None:
    assert of.job(Q("BRK.B", "XNYS")) == {
        "idType": "TICKER",
        "idValue": "BRK/B",
        "exchCode": "US",
        "marketSecDes": "Equity",
    }


def test_pick() -> None:
    assert of.pick({"warning": "No identifier found."}) is None
    assert of.pick({"error": "Invalid idType"}) is None
    assert of.pick({"data": [{"name": "no figi"}]}) is None
    r = of.pick({"data": [{"figi": "F", "compositeFIGI": "", "name": "X INC"}]})
    assert r == of.FigiResult("F", None, None, "X INC")
    etf = of.pick({"data": [{"figi": "F", "name": "VANGUARD S&P 500 ETF", "securityType": "ETP"}]})
    assert etf is not None and etf.security_type == "ETP"


async def test_batches_of_100_and_the_key_header() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return _ok(request)

    client = of.OpenFigiClient("k3y", transport=httpx.MockTransport(handler), sleep=_no_sleep)
    queries = [Q(f"T{i}", "XNAS") for i in range(250)] + [Q("NONE1", "XNYS")]
    result = await client.map(queries)
    assert [len(json.loads(c.content)) for c in calls] == [100, 100, 51]
    assert all(c.headers["x-openfigi-apikey"] == "k3y" for c in calls)
    assert result[Q("T7", "XNAS")] == of.FigiResult("BBG-T7", "BBG-T7", "SC-T7", "T7 INC")
    assert result[Q("NONE1", "XNYS")] is None


async def test_429_waits_and_retries() -> None:
    waits: list[float] = []
    replies = iter([httpx.Response(429, headers={"retry-after": "7"}), httpx.Response(429)])

    def handler(request: httpx.Request) -> httpx.Response:
        return next(replies, None) or _ok(request)

    async def sleep(s: float) -> None:
        waits.append(s)

    client = of.OpenFigiClient("k", transport=httpx.MockTransport(handler), sleep=sleep)
    result = await client.map([Q("AAPL", "XNAS")])
    assert result[Q("AAPL", "XNAS")] is not None
    assert 7.0 in waits and 2.0 in waits  # server's Retry-After, then 2**1


async def test_gives_up_after_repeated_429() -> None:
    t = httpx.MockTransport(lambda r: httpx.Response(429))
    client = of.OpenFigiClient("k", transport=t, sleep=_no_sleep)
    with pytest.raises(of.OpenFigiError, match="429"):
        await client.map([Q("AAPL", "XNAS")])


async def test_bad_replies_raise() -> None:
    short = httpx.MockTransport(lambda r: httpx.Response(200, json=[]))
    with pytest.raises(of.OpenFigiError, match="doesn't match"):
        await of.OpenFigiClient("k", transport=short, sleep=_no_sleep).map([Q("A", "XNAS")])
    err = httpx.MockTransport(lambda r: httpx.Response(401))
    with pytest.raises(of.OpenFigiError, match="401"):
        await of.OpenFigiClient("k", transport=err, sleep=_no_sleep).map([Q("A", "XNAS")])


def test_a_key_is_required() -> None:
    with pytest.raises(ConfigError, match="OPENFIGI_KEY"):
        of.OpenFigiClient(None)
