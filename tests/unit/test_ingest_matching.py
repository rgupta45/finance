"""Company matching rules against a fake repository (LLD 5.1, D-027)."""

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID, uuid4

from finance.ingest.base import EventKind, NormalizedEvent
from finance.ingest.matching import CompanyMatcher, Method, normalize_cik, phrases

ACME, BETA, APPLE_INC, APPLE_HOSP = uuid4(), uuid4(), uuid4(), uuid4()
NOW = datetime(2026, 12, 29, 15, tzinfo=UTC)


class FakeRepo:
    def __init__(self) -> None:
        self.tickers: dict[str, set[UUID]] = {"ACME": {ACME}, "BETA": {BETA}, "DUAL": {ACME, BETA}}
        self.ciks: dict[str, set[UUID]] = {"0000320193": {APPLE_INC}}
        self.aliases: dict[str, dict[UUID, float]] = {
            "acme corp": {ACME: 1.0},
            "beta industries": {BETA: 0.9},
            "apple": {APPLE_INC: 1.0, APPLE_HOSP: 1.0},
        }
        self.trigram_calls = 0

    async def by_tickers(self, tickers: Sequence[str]) -> dict[str, set[UUID]]:
        return {t: self.tickers[t] for t in tickers if t in self.tickers}

    async def by_ciks(self, ciks: Sequence[str]) -> dict[str, set[UUID]]:
        return {c: self.ciks[c] for c in ciks if c in self.ciks}

    async def by_alias(self, phrases: Sequence[str]) -> dict[str, dict[UUID, float]]:
        return {p: self.aliases[p] for p in phrases if p in self.aliases}

    async def by_trigram(self, phrases: Sequence[str], min_similarity: float) -> dict[UUID, float]:
        self.trigram_calls += 1
        return {ACME: 0.7} if "acme corporation" in phrases else {}


def _ev(
    title: str, body: str = "", *, tickers: list[str] | None = None, ciks: list[str] | None = None
) -> NormalizedEvent:
    return NormalizedEvent(
        source="t",
        source_item_id=uuid4().hex,
        kind=EventKind.NEWS,
        published_at=NOW,
        received_at=NOW,
        title=title,
        body=body,
        tickers=tickers or [],
        ciks=ciks or [],
        raw={},
    )


async def test_stated_tickers_and_ciks_link_first() -> None:
    repo = FakeRepo()
    m = await CompanyMatcher(repo).match(_ev("Big news", tickers=["acme"], ciks=["320193"]))
    assert {(x.company_id, x.method, x.status) for x in m} == {
        (ACME, Method.TICKER, "linked"),
        (APPLE_INC, Method.CIK, "linked"),
    }
    assert repo.trigram_calls == 0


async def test_tickers_in_the_text_link() -> None:
    m = await CompanyMatcher(FakeRepo()).match(_ev("Acme (NASDAQ: ACME) jumps"))
    assert [(x.company_id, x.confidence, x.status) for x in m] == [(ACME, 0.9, "linked")]


async def test_exact_alias_links() -> None:
    m = await CompanyMatcher(FakeRepo()).match(_ev("Acme Corp to buy Beta Industries"))
    assert [(x.company_id, x.method, x.status) for x in m] == [
        (ACME, Method.ALIAS, "linked"),
        (BETA, Method.ALIAS, "linked"),
    ]
    assert m[1].confidence == 0.9  # capped by the alias's own confidence


async def test_ambiguous_names_and_tickers_go_to_review() -> None:
    m = await CompanyMatcher(FakeRepo()).match(_ev("Apple results due"))
    assert {x.company_id for x in m} == {APPLE_INC, APPLE_HOSP}
    t = await CompanyMatcher(FakeRepo()).match(_ev("x", tickers=["DUAL"]))
    assert all(x.status == "review" for x in t)


async def test_trigram_only_suggests() -> None:
    m = await CompanyMatcher(FakeRepo()).match(_ev("Acme Corporation expands"))
    assert [(x.company_id, x.method, x.status) for x in m] == [(ACME, Method.TRIGRAM, "review")]
    assert m[0].confidence == 0.63


async def test_threshold_is_a_setting() -> None:
    title = "Beta Industries expands"  # exact alias at confidence 0.9
    assert (await CompanyMatcher(FakeRepo()).match(_ev(title)))[0].status == "linked"
    strict = CompanyMatcher(FakeRepo(), link_threshold=0.95)
    assert (await strict.match(_ev(title)))[0].status == "review"


async def test_a_trigram_match_never_links() -> None:
    # 1a.1e soak (D-148): "star" scored 1.0 against the one-word name of Star Holdings and
    # linked at 0.9; every trigram link in the soak was wrong. Any threshold, any score.
    class ExactRepo(FakeRepo):
        async def by_trigram(
            self, phrases: Sequence[str], min_similarity: float
        ) -> dict[UUID, float]:
            return {ACME: 1.0}

    for threshold in (0.85, 0.5):
        m = await CompanyMatcher(ExactRepo(), link_threshold=threshold).match(
            _ev("Regal serves up a popcorn day star combo")
        )
        assert [(x.method, x.status, x.confidence) for x in m] == [(Method.TRIGRAM, "review", 0.9)]


async def test_nothing_found() -> None:
    assert await CompanyMatcher(FakeRepo()).match(_ev("Markets were quiet")) == []


def test_phrases_and_cik_normalization() -> None:
    grams = phrases(_ev("Acme Corp buys", "the widget unit"))
    assert "acme corp" in grams and "acme corp buys the" in grams
    assert "the" not in grams  # single short words are skipped
    assert normalize_cik("320193") == "0000320193"
    assert normalize_cik("0000320193") == "0000320193"


async def test_stated_tickers_in_any_spelling_match_the_stored_form() -> None:
    repo = FakeRepo()
    repo.tickers["BRK.B"] = {BETA}
    for spelling in ("BRK-B", "brk/b", "BRK.B"):
        m = await CompanyMatcher(repo).match(_ev("Berkshire news", tickers=[spelling]))
        assert [(x.company_id, x.status) for x in m] == [(BETA, "linked")], spelling


async def test_trigram_keeps_only_the_three_closest() -> None:
    # 1a.1e soak: an uncapped trigram step gave about 20 review rows per item (D-145).
    many = {uuid4(): s for s in (0.80, 0.95, 0.76, 0.90, 0.85)}

    class ManyRepo(FakeRepo):
        async def by_trigram(
            self, phrases: Sequence[str], min_similarity: float
        ) -> dict[UUID, float]:
            return many

    m = await CompanyMatcher(ManyRepo()).match(_ev("Something about widgets today"))
    best = sorted(many, key=lambda c: -many[c])[:3]
    assert [x.company_id for x in m] == best


def test_trigram_floor_default_is_strict() -> None:
    from finance.ingest.matching import TRIGRAM_MIN

    assert TRIGRAM_MIN.default == 0.75
