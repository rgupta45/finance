"""SEC ticker list parsing and alias rules (1a.1b, D-141)."""

import httpx
import pytest

from finance.core.errors import ConfigError
from finance.ingest.adapters import sec_tickers as sec

PAYLOAD = {
    "fields": ["cik", "name", "ticker", "exchange"],
    "data": [
        [320193, "Apple Inc.", "AAPL", "Nasdaq"],
        [1067983, "BERKSHIRE HATHAWAY INC", "BRK-B", "NYSE"],
        [1067983, "BERKSHIRE HATHAWAY INC", "BRK-A", "NYSE"],
        [884394, "SPDR S&P 500 ETF TRUST", "SPY", "CBOE"],
        [1, "Some Otc Corp", "SOTC", "OTC"],
        [2, "No Exchange Inc", "NOEX", None],
        ["x", "Bad Cik Inc", "BAD", "Nasdaq"],
        [3, "", "EMPTY", "Nasdaq"],
        [320193, "Apple Inc.", "AAPL", "Nasdaq"],  # duplicate row
        [4, "Short"],  # too short
    ],
}


def test_parse_maps_exchanges_and_skips_the_rest() -> None:
    r = sec.parse(PAYLOAD)
    assert [(x.cik, x.ticker, x.mic) for x in r.listings] == [
        ("0000320193", "AAPL", "XNAS"),
        ("0001067983", "BRK.B", "XNYS"),
        ("0001067983", "BRK.A", "XNYS"),
        ("0000884394", "SPY", "BATS"),
    ]
    assert (r.skipped_exchange, r.skipped_invalid) == (2, 3)
    assert sec.companies(r.listings) == {
        "0000320193": "Apple Inc.",
        "0001067983": "BERKSHIRE HATHAWAY INC",
        "0000884394": "SPDR S&P 500 ETF TRUST",
    }


def test_parse_rejects_a_changed_format() -> None:
    with pytest.raises(ValueError, match="shape"):
        sec.parse({"data": []})
    with pytest.raises(ValueError, match="missing a field"):
        sec.parse({"fields": ["cik", "name"], "data": []})


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Apple Inc.", {"apple inc": 1.0, "apple": 0.8}),
        ("Visa Inc.", {"visa inc": 1.0, "visa": 0.5}),
        ("NVIDIA CORP", {"nvidia corp": 1.0, "nvidia": 0.8}),
        ("CATERPILLAR INC /DE/", {"caterpillar inc": 1.0, "caterpillar": 0.8}),
        ("AMAZON COM INC", {"amazon com inc": 1.0, "amazon": 0.8}),
        ("Goldman Sachs Group Inc", {"goldman sachs group inc": 1.0, "goldman sachs group": 0.95}),
        ("The Walt Disney Company", {"the walt disney company": 1.0, "walt disney": 0.95}),
        ("NVIDIA", {"nvidia": 0.8}),
        ("IBM", {"ibm": 0.5}),
        ("", {}),
    ],
)
def test_alias_variants(name: str, expected: dict[str, float]) -> None:
    assert sec.alias_variants(name) == expected


def test_ticker_and_cik_forms() -> None:
    assert sec.normalize_ticker(" brk-b ") == "BRK.B"
    assert sec.normalize_ticker("BF/B") == "BF.B"
    assert sec.cik10("0000320193") == "0000320193"
    with pytest.raises(ValueError):
        sec.cik10("12a")


def test_a_contact_email_is_required() -> None:
    for missing in (None, "", "not-an-email"):
        with pytest.raises(ConfigError, match="SEC_CONTACT_EMAIL"):
            sec.SecClient(missing)


async def test_requests_name_the_contact_and_parse() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=PAYLOAD)

    client = sec.SecClient("ops@example.org", transport=httpx.MockTransport(handler))
    result = await client.tickers()
    assert len(result.listings) == 4
    assert str(seen[0].url) == sec.URL
    assert seen[0].headers["user-agent"] == "finance-platform ops@example.org"


async def test_http_errors_raise() -> None:
    t = httpx.MockTransport(lambda r: httpx.Response(403))
    with pytest.raises(httpx.HTTPStatusError):
        await sec.SecClient("ops@example.org", transport=t).tickers()


FUNDS = {
    "fields": ["cik", "seriesId", "classId", "symbol"],
    "data": [
        [36405, "S000002839", "C000092055", "VOO"],
        [1137360, "S000018475", "C000051121", "NLR"],
        [1, "S000000001", "C000000001", "ab-c"],  # share-class spelling
        [36405, "S000002839", "C000000002", "VOO"],  # second row for a ticker: ignored
        [2, "not-a-series", "C000000003", "BADS"],
        [3, "S000000004", "", "NOCL"],
        ["x", "S000000005", "C000000005", "BADC"],
        [4, "S000000006", "C000000006", ""],
        [5, "S000000007"],  # too short
    ],
}


def test_parse_funds_keys_share_classes_by_ticker() -> None:
    funds = sec.parse_funds(FUNDS)
    assert sorted(funds) == ["AB.C", "NLR", "VOO"]
    assert funds["VOO"] == sec.SecFund("0000036405", "S000002839", "C000092055", "VOO")
    assert funds["AB.C"].series_id == "S000000001"


@pytest.mark.parametrize(
    "payload",
    [{}, {"fields": "x", "data": []}, {"fields": ["cik", "symbol"], "data": []}],
)
def test_parse_funds_rejects_a_changed_format(payload: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="SEC fund file"):
        sec.parse_funds(payload)


async def test_funds_reads_the_fund_file() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=FUNDS)

    client = sec.SecClient("ops@example.com", transport=httpx.MockTransport(handler))
    assert "VOO" in await client.funds()
    assert seen == [sec.FUNDS_URL]
