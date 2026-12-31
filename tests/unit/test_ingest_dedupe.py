"""Deduplication rules (D-033, LLD 5.1 tests 1-4)."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from finance.ingest.base import EventKind, NormalizedEvent
from finance.ingest.dedupe import (
    ClusterDecision,
    ClusterIndex,
    Decision,
    fingerprint,
    minhash_from_bytes,
    minhash_to_bytes,
    signature,
    url_fingerprint,
)
from finance.ingest.normalize import extract_numbers

NOW = datetime(2026, 12, 29, 15, 0, tzinfo=UTC)
COMPANY = uuid4()
STORY = (
    "Acme Corp said on Tuesday it agreed to sell its widgets division to Beta Industries "
    "in a deal valued at {x}, as the company refocuses on its core software business"
)
# Article length: one changed figure alters only a few of its shingles.
LONG = STORY + (
    ". The sale is expected to close in the second quarter, subject to regulatory approval "
    "and customary closing conditions. Acme will use the proceeds to pay down debt and buy "
    "back shares, its chief executive told analysts on a call. The widgets division employs "
    "about four thousand people across three plants in Ohio and Texas, and Beta Industries "
    "said it plans to keep all of them. Shares of Acme rose in early trading after the news."
)


def _ev(
    body: str,
    *,
    item: str | None = None,
    title: str = "Acme to sell widgets unit",
    url: str | None = None,
    at: datetime = NOW,
    tickers: list[str] | None = None,
    source: str = "test",
) -> NormalizedEvent:
    return NormalizedEvent(
        source=source,
        source_item_id=item or uuid4().hex,
        kind=EventKind.NEWS,
        published_at=at,
        received_at=at,
        title=title,
        body=body,
        url=url,
        numbers=extract_numbers(body),
        tickers=tickers or [],
        raw={},
    )


def _run(
    index: ClusterIndex, ev: NormalizedEvent, company: UUID | None = COMPANY
) -> ClusterDecision:
    fp, ufp = fingerprint(ev, company), url_fingerprint(ev.url)
    decision = index.decide(ev, fp, ufp, company)
    index.apply(decision, ev, fp, ufp, company)
    return decision


def test_fingerprint_is_stable_and_ignores_boilerplate_and_case() -> None:
    a = _ev("SAN JOSE, Calif., Dec. 29, 2026 -- Acme announced results.")
    b = _ev("acme   ANNOUNCED results")
    assert fingerprint(a, COMPANY) == fingerprint(b, COMPANY)
    assert len(fingerprint(a, COMPANY)) == 32
    # Company and UTC date are part of it.
    assert fingerprint(a, COMPANY) != fingerprint(a, uuid4())
    assert fingerprint(a, COMPANY) != fingerprint(
        _ev(a.body or "", at=NOW + timedelta(days=1)), COMPANY
    )


def test_fingerprint_uses_the_utc_date() -> None:
    late_ny = datetime(2026, 12, 29, 23, 30, tzinfo=UTC)  # 18:30 in New York, same UTC day
    a, b = _ev("Acme results", at=NOW), _ev("Acme results", at=late_ny)
    assert fingerprint(a, COMPANY) == fingerprint(b, COMPANY)


def test_url_fingerprint_ignores_tracking_and_www() -> None:
    a = url_fingerprint("https://www.example.com/news/story/?utm_source=x&b=2&a=1#top")
    b = url_fingerprint("http://example.com/news/story?a=1&b=2")
    assert a is not None and a == b
    assert url_fingerprint(None) is None
    assert url_fingerprint("ftp://example.com/x") is None


def test_exact_and_reworded_copies_join_the_cluster() -> None:
    index = ClusterIndex()
    first = _run(index, _ev(STORY.format(x="$2 billion")))
    assert first.decision is Decision.NEW
    copy = _run(index, _ev(STORY.format(x="$2 billion")))
    assert (copy.decision, copy.cluster_id) == (Decision.DUPLICATE, first.cluster_id)
    reworded = _run(index, _ev(STORY.format(x="$2 billion") + ", people familiar said"))
    assert reworded.decision is Decision.DUPLICATE
    assert reworded.cluster_id == first.cluster_id
    assert reworded.similarity is not None and reworded.similarity >= 0.8


def test_different_figures_never_merge() -> None:
    """LLD test 2: "$2B" vs "$20B" is a different story, however similar the text."""
    index = ClusterIndex()
    two = _run(index, _ev(STORY.format(x="$2 billion")))
    twenty = _run(index, _ev(STORY.format(x="$20 billion")))
    assert twenty.decision is Decision.NEW
    assert twenty.cluster_id != two.cluster_id


def test_same_figure_written_differently_still_merges() -> None:
    index = ClusterIndex()
    first = _run(index, _ev(LONG.format(x="$2 billion")))
    other = _run(index, _ev(LONG.format(x="$2,000 million")))
    assert other.decision is Decision.DUPLICATE
    assert other.cluster_id == first.cluster_id


def test_new_figures_make_an_update() -> None:
    """LLD test 4: a later copy that adds a figure is an update, so it can re-alert."""
    index = ClusterIndex()
    first = _run(index, _ev(STORY.format(x="$2 billion")))
    more = _run(index, _ev(STORY.format(x="$2 billion") + " and expects 5% annual savings"))
    assert more.decision is Decision.UPDATE
    assert more.cluster_id == first.cluster_id
    assert more.new_facts == frozenset({("percent", 5.0)})
    # The cluster now knows the 5%, so the same text again is a plain duplicate.
    again = _run(index, _ev(STORY.format(x="$2 billion") + " and expects 5% annual savings"))
    assert again.decision is Decision.DUPLICATE


def test_conflicting_entities_never_merge() -> None:
    index = ClusterIndex()
    _run(index, _ev(STORY.format(x="$2 billion"), tickers=["ACME"]))
    reworded = STORY.format(x="$2 billion") + ", people familiar said"
    assert _run(index, _ev(reworded, tickers=["BETA"])).decision is Decision.NEW
    # Identical words, same company and day: the same story, whatever the payload tags.
    same = _run(index, _ev(STORY.format(x="$2 billion"), tickers=["BETA"]))
    assert same.decision is Decision.DUPLICATE


def test_short_texts_need_a_matching_link() -> None:
    """LLD test 3: "Trading halted" twice can be two halts."""
    index = ClusterIndex()
    a = _run(index, _ev("", title="Trading halted"))
    b = _run(index, _ev("", title="Trading halted"))
    assert (a.decision, b.decision) == (Decision.NEW, Decision.NEW)
    c = _run(index, _ev("", title="Trading halted", url="https://x.com/h?utm_source=a"))
    d = _run(index, _ev("", title="Trading halted", url="https://www.x.com/h"))
    assert c.decision is Decision.NEW
    assert (d.decision, d.cluster_id) == (Decision.DUPLICATE, c.cluster_id)


def test_short_texts_never_merge_on_similarity() -> None:
    index = ClusterIndex()
    _run(index, _ev("", title="Acme shares halted for news pending"))
    other = _run(index, _ev("", title="Acme shares halted for news pending today"))
    assert other.decision is Decision.NEW
    assert signature(_ev("", title="Acme halted")) is None


def test_other_companies_and_old_clusters_dont_match() -> None:
    index = ClusterIndex()
    _run(index, _ev(STORY.format(x="$2 billion")))
    assert _run(index, _ev(STORY.format(x="$2 billion")), company=uuid4()).decision is Decision.NEW
    later = NOW + timedelta(hours=49)
    assert index.prune(later) == 2
    assert _run(index, _ev(STORY.format(x="$2 billion"), at=later)).decision is Decision.NEW


def test_minhash_round_trips_through_bytes() -> None:
    mh = signature(_ev(STORY.format(x="$2 billion")))
    assert mh is not None
    data = minhash_to_bytes(mh)
    assert len(data) == 128 * 8
    back = minhash_from_bytes(data)
    assert back is not None and back.jaccard(mh) == 1.0
    assert minhash_from_bytes(minhash_to_bytes(None)) is None


def test_one_ticker_spelled_two_ways_is_one_story() -> None:
    """A press wire's "BRK-B" and Alpaca's "BRK.B" name the same company: no conflict."""
    index = ClusterIndex()
    first = _run(index, _ev(STORY.format(x="$2 billion"), tickers=["BRK-B"]))
    copy = _run(index, _ev(STORY.format(x="$2 billion") + ", people said", tickers=["BRK.B"]))
    assert (copy.decision, copy.cluster_id) == (Decision.DUPLICATE, first.cluster_id)


# -- D-145: rules from the 1a.1e soak -------------------------------------------------------

HEADLINE = "Frore Systems collaborates with Broadcom to deliver LiquidJet cooling for AI"


def test_same_headline_from_another_source_joins_the_story() -> None:
    # A news summary and the full release: different bodies, same headline (seen live).
    index = ClusterIndex()
    release = _run(index, _ev(LONG.format(x="$2 billion"), title=HEADLINE, source="press_x"))
    summary = _ev("Frore Systems said it is working with Broadcom.", title=HEADLINE.upper())
    joined = _run(index, summary.model_copy(update={"source": "finnhub_news"}))
    assert joined.cluster_id == release.cluster_id
    assert joined.decision is Decision.DUPLICATE
    cluster = index.get(release.cluster_id)
    assert cluster is not None and cluster.sources == {"press_x", "finnhub_news"}


def test_same_headline_from_the_same_source_stays_apart() -> None:
    index = ClusterIndex()
    a = _run(index, _ev("Shares of these companies moved most today: one.", title=HEADLINE))
    b = _run(index, _ev("A different list of companies that moved most today.", title=HEADLINE))
    assert b.decision is Decision.NEW and b.cluster_id != a.cluster_id


def test_short_headlines_dont_match_on_their_own() -> None:
    index = ClusterIndex()
    a = _run(index, _ev("First body about one thing.", title="Most Active Stocks", source="a"))
    b = _run(index, _ev("Another body about something else.", title="Most Active Stocks"))
    assert b.cluster_id != a.cluster_id


def test_same_headline_needs_agreeing_companies_and_facts() -> None:
    index = ClusterIndex()
    a = _run(index, _ev("The deal is worth $2 billion.", title=HEADLINE, source="a"))
    other_company = _run(index, _ev("Body two.", title=HEADLINE, source="b"), uuid4())
    other_figure = _run(index, _ev("The deal is worth $5 billion.", title=HEADLINE, source="c"))
    assert other_company.cluster_id != a.cluster_id
    assert other_figure.cluster_id != a.cluster_id


def test_unknown_company_on_either_side_still_joins() -> None:
    index = ClusterIndex()
    a = _run(index, _ev("Body one.", title=HEADLINE, source="a"), None)
    b = _run(index, _ev("Body two.", title=HEADLINE, source="b"), COMPANY)
    c = _run(index, _ev("Body three.", title=HEADLINE, source="c"), None)
    assert a.cluster_id == b.cluster_id == c.cluster_id


def test_same_headline_older_than_the_window_is_a_new_story() -> None:
    index = ClusterIndex()
    _run(index, _ev("Body one.", title=HEADLINE, source="a"))
    later = _ev("Body two.", title=HEADLINE, source="b", at=NOW + timedelta(hours=49))
    assert _run(index, later).decision is Decision.NEW


def test_filings_never_merge_with_each_other() -> None:
    # 69 different "BofA Finance LLC filed 424B2" filings became one story in the soak.
    index = ClusterIndex()
    body = LONG.format(x="$1 million")
    first = _run(index, _ev(body, title="BofA Finance LLC filed 424B2", source="sec_edgar"))
    second = _run(index, _ev(body, title="BofA Finance LLC filed 424B2", source="sec_edgar"))
    assert second.decision is Decision.NEW and second.cluster_id != first.cluster_id


def test_a_filing_still_joins_a_story_another_source_started() -> None:
    index = ClusterIndex()
    body = LONG.format(x="$2 billion")
    news = _run(index, _ev(body, source="alpaca_news"))
    filing = _run(index, _ev(body, source="sec_edgar"))
    assert filing.cluster_id == news.cluster_id
    # ...but a second filing doesn't join that story too.
    assert _run(index, _ev(body, source="sec_edgar")).cluster_id != news.cluster_id


def test_headline_index_is_pruned_with_its_clusters() -> None:
    index = ClusterIndex()
    _run(index, _ev("Body one.", title=HEADLINE, source="a"))
    assert index.prune(NOW + timedelta(hours=49)) == 1
    assert _run(index, _ev("Body two.", title=HEADLINE, source="b")).decision is Decision.NEW


def test_a_story_never_collects_two_different_companies_by_headline() -> None:
    # Review of D-145: a story started without a company must not take X and then Y.
    index = ClusterIndex()
    x, y = uuid4(), uuid4()
    a = _run(index, _ev("Body one.", title=HEADLINE, source="a"), None)
    b = _run(index, _ev("Body two.", title=HEADLINE, source="b"), x)
    c = _run(index, _ev("Body three.", title=HEADLINE, source="c"), y)
    assert b.cluster_id == a.cluster_id
    assert c.cluster_id != a.cluster_id


def test_a_daily_headline_joins_todays_story_not_yesterdays() -> None:
    index = ClusterIndex()
    day1 = _run(index, _ev("Monday's list: one.", title=HEADLINE, source="a"))
    _run(index, _ev("Monday's copy.", title=HEADLINE, source="b"))
    tuesday = NOW + timedelta(hours=24)
    day2 = _run(index, _ev("Tuesday's list: two.", title=HEADLINE, source="a", at=tuesday))
    assert day2.cluster_id != day1.cluster_id  # a repeats itself: a new story
    copy = _run(index, _ev("Tuesday's copy.", title=HEADLINE, source="b", at=tuesday))
    assert copy.cluster_id == day2.cluster_id
