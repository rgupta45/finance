"""Ingestion against real Postgres as app_rw: idempotency, clusters, matching, add-only events."""

import secrets
import string
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine

from finance.core.db import shared_session
from finance.ingest.base import EventKind, NormalizedEvent
from finance.ingest.dedupe import Decision
from finance.ingest.matching import CompanyMatcher, Method, SqlCompanyRepository
from finance.ingest.normalize import extract_numbers
from finance.ingest.pipeline import IngestPipeline

pytestmark = pytest.mark.integration

STORY = (
    "{name} said on Tuesday it agreed to sell its widgets division to another maker in a "
    "deal valued at {x}, as the company refocuses on its core software and cloud business"
)


def _ticker() -> str:
    return "Z" + "".join(secrets.choice(string.ascii_uppercase) for _ in range(4))


async def _company(rw: AsyncEngine, name: str, ticker: str) -> UUID:
    async with shared_session(rw) as s:
        cid = (
            await s.execute(
                text("INSERT INTO ref.company (name) VALUES (:n) RETURNING company_id"),
                {"n": name},
            )
        ).scalar_one()
        await s.execute(
            text(
                "INSERT INTO ref.listing (company_id, ticker, exchange, currency, valid_from) "
                "VALUES (:c, :t, 'XNAS', 'USD', '2000-01-01')"
            ),
            {"c": cid, "t": ticker},
        )
        await s.execute(
            text(
                "INSERT INTO ref.alias (company_id, text_norm, source, confidence) "
                "VALUES (:c, :a, 'seed', 1.0)"
            ),
            {"c": cid, "a": name.lower()},
        )
    return UUID(str(cid))


def _ev(source: str, body: str, *, item: str | None = None, **kw: object) -> NormalizedEvent:
    now = datetime.now(UTC)
    return NormalizedEvent(
        source=source,
        source_item_id=item or uuid4().hex,
        kind=EventKind.NEWS,
        published_at=now - timedelta(seconds=2),
        received_at=now,
        body=body,
        numbers=extract_numbers(body),
        raw={"id": item},
        **({"title": "Widgets unit to be sold"} | kw),  # type: ignore[arg-type]
    )


async def test_ingest_is_idempotent_and_clusters_copies(rw: AsyncEngine) -> None:
    ticker, name = _ticker(), f"Qorvex{secrets.token_hex(3)} Systems"
    company = await _company(rw, name, ticker)
    src_a, src_b = f"test-a-{uuid4().hex[:8]}", f"test-b-{uuid4().hex[:8]}"
    body = STORY.format(name=name, x="$2 billion")
    pipe = IngestPipeline(rw)

    first = _ev(src_a, body, item="1", tickers=[ticker])
    (r1,) = await pipe.ingest(src_a, [first])
    assert r1.stored and r1.decision is Decision.NEW
    assert [(m.company_id, m.method, m.status) for m in r1.matches] == [
        (company, Method.TICKER, "linked")
    ]
    # Redelivery of the same item: nothing new is stored.
    (again,) = await pipe.ingest(src_a, [first])
    assert not again.stored
    # The same story from another source joins the cluster.
    (r2,) = await pipe.ingest(src_b, [_ev(src_b, body, tickers=[ticker])])
    assert (r2.decision, r2.cluster_id) == (Decision.DUPLICATE, r1.cluster_id)
    # A different figure is a different story.
    (r3,) = await pipe.ingest(src_b, [_ev(src_b, STORY.format(name=name, x="$20 billion"))])
    assert r3.decision is Decision.NEW

    async with shared_session(rw) as s:
        n = await s.execute(
            text("SELECT count(*) FROM events.event WHERE source = :s AND source_item_id = '1'"),
            {"s": src_a},
        )
        assert n.scalar_one() == 1
        cluster = (
            await s.execute(
                text(
                    "SELECT company_id, source_count, sources, octet_length(minhash) AS mh "
                    "FROM events.event_cluster WHERE cluster_id = :c"
                ),
                {"c": r1.cluster_id},
            )
        ).one()
        assert (cluster.company_id, cluster.source_count) == (company, 2)
        assert sorted(cluster.sources) == sorted([src_a, src_b])
        assert cluster.mh == 128 * 8
        link = (
            await s.execute(
                text("SELECT method, status FROM events.event_company WHERE event_id = :e"),
                {"e": r1.event_id},
            )
        ).one()
        assert tuple(link) == ("ticker", "linked")
        health = (
            await s.execute(
                text("SELECT items_1h, p50_lag_ms FROM events.source_health WHERE source = :s"),
                {"s": src_a},
            )
        ).one()
        assert health.items_1h == 2 and health.p50_lag_ms is not None


async def test_other_processes_see_stored_clusters(rw: AsyncEngine) -> None:
    name = f"Plenvo{secrets.token_hex(3)} Labs"
    src = f"test-{uuid4().hex[:8]}"
    body = STORY.format(name=name, x="$3 billion")
    (first,) = await IngestPipeline(rw).ingest(src, [_ev(src, body)])
    # A fresh process that hasn't loaded its index still finds the exact copy in the DB...
    (copy,) = await IngestPipeline(rw).ingest(src, [_ev(src, body)])
    assert (copy.decision, copy.cluster_id) == (Decision.DUPLICATE, first.cluster_id)
    # ...and one that loaded its index finds a reworded copy too.
    loaded = IngestPipeline(rw)
    assert await loaded.load_index() >= 1
    (near,) = await loaded.ingest(src, [_ev(src, body + ", the company said")])
    assert (near.decision, near.cluster_id) == (Decision.DUPLICATE, first.cluster_id)


async def test_app_rw_cannot_change_or_delete_events(rw: AsyncEngine) -> None:
    src = f"test-{uuid4().hex[:8]}"
    (r,) = await IngestPipeline(rw).ingest(src, [_ev(src, "Something happened at a company")])
    for sql in (
        "UPDATE events.event SET title = 'x' WHERE event_id = :e",
        "DELETE FROM events.event WHERE event_id = :e",
    ):
        with pytest.raises(ProgrammingError, match="permission denied"):
            async with shared_session(rw) as s:
                await s.execute(text(sql), {"e": r.event_id})


async def test_sql_matcher_alias_and_trigram(rw: AsyncEngine) -> None:
    name = f"Vantrel{secrets.token_hex(2)} Dynamics"
    company = await _company(rw, name, _ticker())
    async with shared_session(rw) as s:
        matcher = CompanyMatcher(SqlCompanyRepository(s))
        exact = await matcher.match(_ev("x", f"{name} wins a contract"))
        assert [(m.company_id, m.method, m.status) for m in exact] == [
            (company, Method.ALIAS, "linked")
        ]
        close = await matcher.match(_ev("x", f"{name[:-1]} wins a contract"))  # one letter off
        assert [(m.company_id, m.method, m.status) for m in close] == [
            (company, Method.TRIGRAM, "review")
        ]


async def test_nul_characters_dont_lose_the_event(rw: AsyncEngine) -> None:
    src = f"test-{uuid4().hex[:8]}"
    ev = _ev(src, "A body with a stray \x00 character in it from a scraped page")
    ev = ev.model_copy(update={"raw": {"html": "<p>\x00</p>"}})
    (r,) = await IngestPipeline(rw).ingest(src, [ev])
    assert r.stored


async def test_share_class_news_from_alpaca_and_finnhub_links(rw: AsyncEngine) -> None:
    from finance.ingest.adapters.alpaca_news import normalize_news as alpaca_news
    from finance.ingest.adapters.finnhub import NEWS_SOURCE
    from finance.ingest.adapters.finnhub import normalize_news as finnhub_news
    from finance.ingest.adapters.sec_tickers import normalize_ticker
    from finance.ingest.base import RawItem

    base = _ticker()
    stored = normalize_ticker(f"{base}-B")  # the SEC writes "XYZ-B"; we store "XYZ.B"
    company = await _company(rw, f"Classb{secrets.token_hex(3)} Holdings", stored)
    now = datetime.now(UTC)
    alpaca = alpaca_news(
        RawItem(
            source="alpaca_news",
            source_item_id=uuid4().hex,
            received_at=now,
            payload={
                "id": secrets.randbelow(10**9),
                "headline": "Class B shares rise",
                "symbols": [f"{base}.B"],
                "created_at": now.isoformat(),
            },
        )
    )
    finnhub = finnhub_news(
        RawItem(
            source=NEWS_SOURCE,
            source_item_id=uuid4().hex,
            received_at=now,
            payload={
                "id": secrets.randbelow(10**9),
                "headline": "Class B holders meet",
                "summary": "A different story about the class B stock.",
                "related": f"{base}.B",
                "datetime": int(now.timestamp()),
                "url": f"https://example.com/{uuid4().hex}",
            },
        )
    )
    results = await IngestPipeline(rw).ingest("test-share-class", [*alpaca, *finnhub])
    assert len(results) == 2
    for r in results:
        assert [(m.company_id, m.status) for m in r.matches] == [(company, "linked")]


async def test_same_headline_merges_across_sources_and_restarts(rw: AsyncEngine) -> None:
    # D-145: a summary and the full release share a headline but not a body.
    tag = secrets.token_hex(4)
    headline = f"Nortavel {tag} unveils a liquid cooling system for large AI data centers"
    src_a, src_b = f"test-a-{uuid4().hex[:8]}", f"test-b-{uuid4().hex[:8]}"
    first = await IngestPipeline(rw).ingest(
        src_a, [_ev(src_a, STORY.format(name="Nortavel", x="$3 million"), title=headline)]
    )
    # Another process (fresh index, loaded from the database) sees the headline.
    later = IngestPipeline(rw)
    await later.load_index()
    copy = _ev(src_b, "Nortavel showed its new system.", title=headline.upper())
    [second] = await later.ingest(src_b, [copy])
    assert second.cluster_id == first[0].cluster_id
    async with shared_session(rw) as s:
        row = (
            await s.execute(
                text("SELECT source_count FROM events.event_cluster WHERE cluster_id = :c"),
                {"c": first[0].cluster_id},
            )
        ).one()
    assert row.source_count == 2


async def test_identical_filings_stay_separate_stories(rw: AsyncEngine) -> None:
    # D-145: in the soak, 69 different 424B2 filings with the same text became one story.
    body = STORY.format(name=f"Filer{secrets.token_hex(3)}", x="$1 million")
    title = f"Filer {secrets.token_hex(3)} filed 424B2"
    [a] = await IngestPipeline(rw).ingest("sec_edgar", [_ev("sec_edgar", body, title=title)])
    # A second process (the exact-copy check across processes) and the same process.
    other = IngestPipeline(rw)
    [b] = await other.ingest("sec_edgar", [_ev("sec_edgar", body, title=title)])
    [c] = await other.ingest("sec_edgar", [_ev("sec_edgar", body, title=title)])
    assert len({a.cluster_id, b.cluster_id, c.cluster_id}) == 3


async def test_a_filing_in_a_news_story_keeps_the_next_filing_out(rw: AsyncEngine) -> None:
    # Review of D-145: the cross-process copy check must not add a second filing to a
    # story through another source's copy.
    src = f"test-news-{uuid4().hex[:8]}"
    body = STORY.format(name=f"Filer{secrets.token_hex(3)}", x="$4 million")
    title = f"Filer {secrets.token_hex(3)} agrees to sell its widgets division"
    [news] = await IngestPipeline(rw).ingest(src, [_ev(src, body, title=title)])
    [first] = await IngestPipeline(rw).ingest("sec_edgar", [_ev("sec_edgar", body, title=title)])
    assert first.cluster_id == news.cluster_id
    [second] = await IngestPipeline(rw).ingest("sec_edgar", [_ev("sec_edgar", body, title=title)])
    assert second.cluster_id != news.cluster_id


async def test_a_trigram_link_left_by_the_old_version_is_undone_at_start(rw: AsyncEngine) -> None:
    # D-148: during a deploy the previous version can still store a trigram link after
    # migration 0005 ran. The next start moves it to review, and the story's company is
    # read from current links, so a reworded copy about no company still merges.
    wrong = await _company(rw, f"Quorvex{secrets.token_hex(2)} Holdings", _ticker())
    src = f"test-{uuid4().hex[:8]}"
    body = STORY.format(name="A maker", x="$2 million")
    (first,) = await IngestPipeline(rw).ingest(src, [_ev(src, body)])
    async with shared_session(rw) as s:
        await s.execute(
            text(
                "INSERT INTO events.event_company (event_id, company_id, confidence, method, "
                "status) VALUES (:e, :c, 0.9, 'trigram', 'linked')"
            ),
            {"e": first.event_id, "c": wrong},
        )
    fresh = IngestPipeline(rw)
    await fresh.load_index()
    async with shared_session(rw) as s:
        status = (
            await s.execute(
                text(
                    "SELECT status FROM events.event_company "
                    "WHERE event_id = :e AND company_id = :c"
                ),
                {"e": first.event_id, "c": wrong},
            )
        ).scalar_one()
    assert status == "review"
    (near,) = await fresh.ingest(src, [_ev(src, body + ", the company said")])
    assert (near.decision, near.cluster_id) == (Decision.DUPLICATE, first.cluster_id)
