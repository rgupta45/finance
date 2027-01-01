"""ETF lookup when watched (D-147): which funds are accepted, and the lookup's requests."""

from typing import cast

import pytest

from finance.ingest import funds
from finance.ingest.adapters.openfigi import FigiQuery, FigiResult, OpenFigiClient
from finance.ingest.adapters.sec_tickers import SecClient, SecFund

VOO = SecFund("0000036405", "S000002839", "C000092055", "VOO")
VFIAX = SecFund("0000036405", "S000002839", "C000001234", "VFIAX")
ETF = FigiResult("F1", "BBG0015VYNT4", "BBG001TC6MC1", "VANGUARD S&P 500 ETF", "ETP")
MUTUAL = FigiResult("F2", "F2", None, "VANGUARD 500 INDEX-ADM", "Open-End Fund")


def test_check_accepts_exchange_traded_funds_only() -> None:
    info = funds.check("VOO", VOO, ETF)
    assert (info.name, info.fund.series_id) == ("VANGUARD S&P 500 ETF", "S000002839")
    with pytest.raises(funds.FundNotFound, match="not in the SEC company or fund lists"):
        funds.check("NOPE", None, None)
    with pytest.raises(funds.FundNotFound, match="OpenFIGI has no record"):
        funds.check("VOO", VOO, None)
    with pytest.raises(funds.FundNotFound, match=r"doesn't trade on an exchange \(Open-End"):
        funds.check("VFIAX", VFIAX, MUTUAL)
    with pytest.raises(funds.FundNotFound, match="unknown type"):
        funds.check("VOO", VOO, FigiResult("F", None, None, "X", None))


class _Sec:
    def __init__(self) -> None:
        self.calls = 0

    async def funds(self) -> dict[str, SecFund]:
        self.calls += 1
        return {"VOO": VOO, "VFIAX": VFIAX}


class _Figi:
    def __init__(self) -> None:
        self.queries: list[FigiQuery] = []

    async def map(self, queries: list[FigiQuery]) -> dict[FigiQuery, FigiResult | None]:
        self.queries += queries
        return {q: ETF if q.ticker == "VOO" else MUTUAL for q in queries}


async def test_finder_reads_the_fund_file_once_and_asks_figi_only_for_funds() -> None:
    sec, figi = _Sec(), _Figi()
    find = funds.finder(cast(SecClient, sec), cast(OpenFigiClient, figi))
    assert (await find("VOO")).name == "VANGUARD S&P 500 ETF"
    with pytest.raises(funds.FundNotFound, match="doesn't trade on an exchange"):
        await find("VFIAX")
    with pytest.raises(funds.FundNotFound, match="not in the SEC"):
        await find("ZZZZ")
    assert sec.calls == 1
    assert [q.ticker for q in figi.queries] == ["VOO", "VFIAX"]  # none for ZZZZ
