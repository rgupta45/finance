"""ETFs on the watch list (D-147): looked up when watched, not loaded in bulk.

The SEC company list has operating companies (and a few dozen Cboe ETFs). Other ETFs are
only in the SEC fund file, which gives a trust CIK, a series id, a class id and the ticker:
no name and no exchange. So when someone watches a ticker we don't know:

  1. the SEC fund file says whether it is a fund, and which series (fund) it is;
  2. OpenFIGI gives the name and says whether it trades on an exchange ("ETP") or is a
     mutual fund ("Open-End Fund"); only exchange-traded funds can be watched;
  3. the fund becomes a `ref.company` row identified by `sec_series` (and `sec_class`, and
     its FIGIs), with one listing for the ticker and aliases from its name.

The trust CIK is not stored as the fund's identifier: one trust (Vanguard Index Funds) holds
dozens of funds, so its filings can't be linked to one of them. A fund has no CIK, so the
nightly SEC refresh leaves its listing alone unless the company list gives its exchange and
ticker to a company (see company_master). The same nightly job closes fund listings whose
ticker the fund file no longer gives to that fund (`close_gone`): a closed fund, or a
ticker change.

The exchange is not in either source. It defaults to NYSE Arca (ARCX), where most US ETFs
list; `watch add --exchange` sets it, and moves a fund already on file to that exchange.
It is informational: news and prices go by ticker.
"""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from finance.ingest import company_master as cm
from finance.ingest.adapters.openfigi import FigiQuery, FigiResult, OpenFigiClient
from finance.ingest.adapters.sec_tickers import SecClient, SecFund, alias_variants

log = logging.getLogger(__name__)

DEFAULT_EXCHANGE = "ARCX"  # NYSE Arca
EXCHANGE_TRADED = frozenset({"ETP"})  # OpenFIGI securityType for ETFs and ETNs
SERIES_SCHEME = "sec_series"
CLASS_SCHEME = "sec_class"
# A fund file with fewer rows than this is treated as truncated: nothing is closed.
MIN_FUND_FILE_ROWS = 10_000


class FundNotFound(LookupError):
    pass


@dataclass(frozen=True)
class FundInfo:
    fund: SecFund
    name: str
    figi: FigiResult


FundFinder = Callable[[str], Awaitable[FundInfo]]


def check(ticker: str, fund: SecFund | None, figi: FigiResult | None) -> FundInfo:
    """Accept an exchange-traded fund, or say why not."""
    if fund is None:
        raise FundNotFound(f"{ticker} is not in the SEC company or fund lists")
    if figi is None or not figi.name:
        raise FundNotFound(f"{ticker} is an SEC fund, but OpenFIGI has no record of it")
    if figi.security_type not in EXCHANGE_TRADED:
        kind = figi.security_type or "unknown type"
        raise FundNotFound(f"{ticker} is a fund that doesn't trade on an exchange ({kind})")
    return FundInfo(fund, figi.name, figi)


def finder(sec: SecClient, figi: OpenFigiClient) -> FundFinder:
    """The network lookup: the SEC fund file (read once per finder) and OpenFIGI."""
    cache: dict[str, SecFund] | None = None

    async def find(ticker: str) -> FundInfo:
        nonlocal cache
        if cache is None:
            cache = await sec.funds()
        fund = cache.get(ticker)
        result = None
        if fund is not None:
            q = FigiQuery(ticker, DEFAULT_EXCHANGE)
            result = (await figi.map([q])).get(q)
        return check(ticker, fund, result)

    return find


async def apply_fund(
    session: AsyncSession, info: FundInfo, exchange: str, today: date
) -> tuple[UUID, bool]:
    """Create or reuse the fund and its current listing. Returns (listing id, created)."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": cm.LOCK_KEY}
    )
    ticker = info.fund.ticker
    current = (
        await session.execute(
            text(
                "SELECT l.listing_id, l.company_id, "
                "EXISTS (SELECT 1 FROM ref.identifier i WHERE i.company_id = l.company_id "
                "  AND i.scheme = :s AND i.value = :v AND i.valid_to IS NULL "
                "  AND i.known_to IS NULL) AS same_fund "
                "FROM ref.listing l WHERE l.exchange = :x AND l.ticker = :t "
                "AND l.valid_to IS NULL AND l.known_to IS NULL"
            ),
            {"x": exchange, "t": ticker, "s": SERIES_SCHEME, "v": info.fund.series_id},
        )
    ).first()
    if current is not None:
        if not current.same_fund:
            raise FundNotFound(f"{ticker} on {exchange} already belongs to another company")
        return UUID(str(current.listing_id)), False
    # The same fund under this ticker on another exchange: it moves here.
    await session.execute(
        text(
            "UPDATE ref.listing l SET valid_to = :d FROM ref.identifier i "
            "WHERE i.company_id = l.company_id AND i.scheme = :s AND i.value = :v "
            "AND i.valid_to IS NULL AND i.known_to IS NULL "
            "AND l.ticker = :t AND l.exchange <> :x AND l.valid_to IS NULL AND l.known_to IS NULL"
        ),
        {"d": today, "s": SERIES_SCHEME, "v": info.fund.series_id, "t": ticker, "x": exchange},
    )

    company = (
        await session.execute(
            text(
                "SELECT company_id FROM ref.identifier WHERE scheme = :s AND value = :v "
                "AND valid_to IS NULL AND known_to IS NULL"
            ),
            {"s": SERIES_SCHEME, "v": info.fund.series_id},
        )
    ).scalar_one_or_none()
    if company is None:
        company = (
            await session.execute(
                text("INSERT INTO ref.company (name) VALUES (:n) RETURNING company_id"),
                {"n": info.name},
            )
        ).scalar_one()
        figi = info.figi
        ids = [(SERIES_SCHEME, info.fund.series_id), (CLASS_SCHEME, info.fund.class_id)]
        ids.append(("figi_composite", figi.composite_figi or figi.figi))
        if figi.share_class_figi:
            ids.append(("figi_share_class", figi.share_class_figi))
        await session.execute(
            text(
                "INSERT INTO ref.identifier (company_id, scheme, value, valid_from) "
                "SELECT :c, s, v, :d FROM unnest(CAST(:s AS text[]), CAST(:v AS text[])) "
                "AS t(s, v)"
            ),
            {"c": company, "s": [i[0] for i in ids], "v": [i[1] for i in ids], "d": today},
        )
        aliases = [(company, t, c) for t, c in alias_variants(info.name).items()]
        await cm.upsert_aliases(session, aliases, "openfigi")
    listing = (
        await session.execute(
            text(
                "INSERT INTO ref.listing (company_id, ticker, exchange, currency, valid_from) "
                "VALUES (:c, :t, :x, :cur, :d) RETURNING listing_id"
            ),
            {"c": company, "t": ticker, "x": exchange, "cur": cm.CURRENCY, "d": today},
        )
    ).scalar_one()
    log.info("fund added: %s (%s) on %s", ticker, info.fund.series_id, exchange)
    return UUID(str(listing)), True


async def close_gone(session: AsyncSession, fund_file: dict[str, SecFund], today: date) -> int:
    """Close fund listings whose ticker the SEC fund file no longer gives to that fund."""
    if len(fund_file) < MIN_FUND_FILE_ROWS:
        raise ValueError(f"SEC fund file has only {len(fund_file)} tickers; not closing any")
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": cm.LOCK_KEY}
    )
    rows = await session.execute(
        text(
            "SELECT l.listing_id, l.ticker, i.value AS series FROM ref.listing l "
            "JOIN ref.identifier i ON i.company_id = l.company_id AND i.scheme = :s "
            "AND i.valid_to IS NULL AND i.known_to IS NULL "
            "WHERE l.valid_to IS NULL AND l.known_to IS NULL"
        ),
        {"s": SERIES_SCHEME},
    )
    gone = [
        r.listing_id
        for r in rows
        if (f := fund_file.get(r.ticker)) is None or f.series_id != r.series
    ]
    if gone:
        await session.execute(
            text("UPDATE ref.listing SET valid_to = :d WHERE listing_id = ANY(:i)"),
            {"d": today, "i": gone},
        )
        log.warning("%d fund listing(s) closed: no longer in the SEC fund file", len(gone))
    return len(gone)
