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
