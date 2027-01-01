"""Which companies an event is about (LLD 5.1 `CompanyMatcher`, D-027).

Order, stopping at the first step that links something:
  1. identifiers the payload states (tickers 1.0, CIKs 1.0), then tickers written in the
     text as "(NASDAQ: X)" or "$X" (0.9);
  2. exact alias: a phrase of the headline (or the start of the body) equals a known name;
  3. trigram: a phrase is close to a known name. Only the 3 closest companies are kept, at
     similarity 0.75 or more: in the 1a.1e soak, 0.6 and no cap gave about 20 review rows
     per item (D-145). **A trigram match is always `review`, never `linked`** (D-148): in
     the soak every trigram link was wrong, mostly one common word ("star", "flex",
     "post") scoring 1.0 against a one-word name that the exact-alias step had rightly
     kept below the threshold.
A match at or above `ingest.match_link_threshold` is `linked`; below it, `review`, for
the owner to confirm. When a name or ticker belongs to several companies, each gets a low
confidence, so it goes to review: a wrong link is worse than a missed one.

The repository protocol keeps the rules testable without a database; `SqlCompanyRepository`
is the real one.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Protocol
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from finance.core.settings import REGISTRY, Scope, SettingDef
from finance.ingest.base import NormalizedEvent
from finance.ingest.normalize import canonical_ticker, extract_tickers, tokens

_INSTALLATION: frozenset[Scope] = frozenset({"installation"})
LINK_THRESHOLD = REGISTRY.register(
    SettingDef(
        "ingest.match_link_threshold",
        float,
        0.85,
        _INSTALLATION,
        "Company matches at or above this confidence link; below, they go to review (D-027).",
    )
)
TRIGRAM_MIN = REGISTRY.register(
    SettingDef(
        "ingest.match_trigram_min",
        float,
        0.75,
        _INSTALLATION,
        "Smallest trigram similarity between a phrase and a company name worth reviewing.",
    )
)

CONF_EXPLICIT = 1.0
CONF_TEXT_TICKER = 0.9
CONF_ALIAS = 0.95
TRIGRAM_SCALE = 0.9
CONF_AMBIGUOUS = 0.5
MAX_PHRASE_WORDS = 4
MAX_TRIGRAM_CANDIDATES = 3  # closest companies kept from the trigram step (D-145)
BODY_WORDS = 40  # how much of the body to search for names, after the headline
MIN_UNIGRAM_CHARS = 4  # single words shorter than this are too ambiguous to look up


class Method(StrEnum):
    TICKER = "ticker"
    CIK = "cik"
    ALIAS = "alias"
    TRIGRAM = "trigram"


Status = Literal["linked", "review"]


@dataclass(frozen=True)
class CompanyMatch:
    company_id: UUID
    confidence: float
    method: Method
    status: Status


class CompanyRepository(Protocol):
    async def by_tickers(self, tickers: Sequence[str]) -> dict[str, set[UUID]]: ...

    async def by_ciks(self, ciks: Sequence[str]) -> dict[str, set[UUID]]: ...

    async def by_alias(self, phrases: Sequence[str]) -> dict[str, dict[UUID, float]]:
        """Exact matches: phrase -> {company: alias confidence}."""
        ...

    async def by_trigram(self, phrases: Sequence[str], min_similarity: float) -> dict[UUID, float]:
        """Best similarity per company over all phrases, at least `min_similarity`."""
        ...


def normalize_cik(cik: str) -> str:
    """SEC CIKs are stored as 10 digits, zero-padded."""
    digits = cik.strip().lstrip("0")
    return digits.zfill(10) if digits.isdigit() else cik.strip()


def phrases(ev: NormalizedEvent) -> list[str]:
    """Word n-grams (1-4) of the headline and the start of the body, in order, unique."""
    words = tokens(ev.title or "")
    words += tokens(ev.body or "")[:BODY_WORDS]
    seen: dict[str, None] = {}
    for n in range(1, MAX_PHRASE_WORDS + 1):
        for i in range(len(words) - n + 1):
            phrase = " ".join(words[i : i + n])
            if n == 1 and len(phrase) < MIN_UNIGRAM_CHARS:
                continue
            seen.setdefault(phrase, None)
    return list(seen)


def _from_lookup(
    found: dict[str, set[UUID]], conf: float, method: Method
) -> dict[UUID, tuple[float, Method]]:
    out: dict[UUID, tuple[float, Method]] = {}
    for companies in found.values():
        c = conf if len(companies) == 1 else CONF_AMBIGUOUS
        for cid in companies:
            if cid not in out or out[cid][0] < c:
                out[cid] = (c, method)
    return out


def _merge(*parts: dict[UUID, tuple[float, Method]]) -> dict[UUID, tuple[float, Method]]:
    out: dict[UUID, tuple[float, Method]] = {}
    for part in parts:
        for cid, (c, m) in part.items():
            if cid not in out or out[cid][0] < c:
                out[cid] = (c, m)
    return out


class CompanyMatcher:
    def __init__(
        self,
        repo: CompanyRepository,
        *,
        link_threshold: float = LINK_THRESHOLD.default,
        trigram_min: float = TRIGRAM_MIN.default,
    ) -> None:
        self._repo = repo
        self._threshold = link_threshold
        self._trigram_min = trigram_min

    def _result(self, found: dict[UUID, tuple[float, Method]]) -> list[CompanyMatch]:
        matches = [
            CompanyMatch(
                cid,
                round(c, 2),
                m,
                "linked" if c >= self._threshold and m is not Method.TRIGRAM else "review",
            )
            for cid, (c, m) in found.items()
        ]
        return sorted(matches, key=lambda x: (-x.confidence, str(x.company_id)))

    async def match(self, ev: NormalizedEvent) -> list[CompanyMatch]:
        """All companies the event may be about, best first. Empty if none."""
        stated = _upper_unique(ev.tickers)
        in_text = [
            t for t in extract_tickers(f"{ev.title or ''}\n{ev.body or ''}") if t not in stated
        ]
        explicit = _merge(
            _from_lookup(await self._repo.by_tickers(stated), CONF_EXPLICIT, Method.TICKER)
            if stated
            else {},
            _from_lookup(
                await self._repo.by_ciks([normalize_cik(c) for c in ev.ciks]),
                CONF_EXPLICIT,
                Method.CIK,
            )
            if ev.ciks
            else {},
            _from_lookup(await self._repo.by_tickers(in_text), CONF_TEXT_TICKER, Method.TICKER)
            if in_text
            else {},
        )
        if any(c >= self._threshold for c, _ in explicit.values()):
            return self._result(explicit)

        grams = phrases(ev)
        if not grams:
            return self._result(explicit)
        exact = await self._repo.by_alias(grams)
        alias: dict[UUID, tuple[float, Method]] = {}
        for companies in exact.values():
            for cid, alias_conf in companies.items():
                c = min(CONF_ALIAS, alias_conf) if len(companies) == 1 else CONF_AMBIGUOUS
                if cid not in alias or alias[cid][0] < c:
                    alias[cid] = (c, Method.ALIAS)
        found = _merge(explicit, alias)
        if any(c >= self._threshold for c, _ in found.values()):
            return self._result(found)

        similar = await self._repo.by_trigram(grams, self._trigram_min)
        closest = sorted(similar.items(), key=lambda x: (-x[1], str(x[0])))
        trigram = {
            cid: (s * TRIGRAM_SCALE, Method.TRIGRAM) for cid, s in closest[:MAX_TRIGRAM_CANDIDATES]
        }
        return self._result(_merge(found, trigram))


def _upper_unique(values: Iterable[str]) -> list[str]:
    """Stated tickers in the stored form, whatever spelling the source used (BRK-B, BRK/B)."""
    return list(dict.fromkeys(canonical_ticker(v) for v in values if v.strip()))


class SqlCompanyRepository:
    """Reads ref.* inside the caller's session (app_rw may read them)."""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def _pairs(self, sql: str, values: Sequence[str]) -> dict[str, set[UUID]]:
        out: dict[str, set[UUID]] = {}
        if not values:
            return out
        for key, cid in await self._s.execute(text(sql), {"v": list(values)}):
            out.setdefault(key, set()).add(cid)
        return out

    async def by_tickers(self, tickers: Sequence[str]) -> dict[str, set[UUID]]:
        return await self._pairs(
            "SELECT l.ticker, l.company_id FROM ref.listing l "
            "WHERE l.ticker = ANY(:v) AND l.valid_to IS NULL AND l.known_to IS NULL",
            tickers,
        )

    async def by_ciks(self, ciks: Sequence[str]) -> dict[str, set[UUID]]:
        return await self._pairs(
            "SELECT i.value, i.company_id FROM ref.identifier i "
            "WHERE i.scheme = 'cik' AND i.value = ANY(:v) "
            "AND i.valid_to IS NULL AND i.known_to IS NULL",
            ciks,
        )

    async def by_alias(self, phrases: Sequence[str]) -> dict[str, dict[UUID, float]]:
        out: dict[str, dict[UUID, float]] = {}
        if not phrases:
            return out
        rows = await self._s.execute(
            text(
                "SELECT a.text_norm, a.company_id, max(a.confidence) AS conf FROM ref.alias a "
                "JOIN ref.company c USING (company_id) "
                "WHERE a.text_norm = ANY(:v) AND c.status = 'active' GROUP BY 1, 2"
            ),
            {"v": list(phrases)},
        )
        for phrase, cid, conf in rows:
            out.setdefault(phrase, {})[cid] = float(conf)
        return out

    async def by_trigram(self, phrases: Sequence[str], min_similarity: float) -> dict[UUID, float]:
        if not phrases:
            return {}
        # `%` uses the GIN trigram index with this threshold; transaction-local.
        await self._s.execute(
            text("SELECT set_config('pg_trgm.similarity_threshold', :t, true)"),
            {"t": str(min_similarity)},
        )
        rows = await self._s.execute(
            text(
                "SELECT a.company_id, max(similarity(a.text_norm, q.p)) AS s "
                "FROM unnest(CAST(:v AS text[])) AS q(p) "
                "JOIN ref.alias a ON a.text_norm % q.p "
                "JOIN ref.company c ON c.company_id = a.company_id AND c.status = 'active' "
                "GROUP BY a.company_id"
            ),
            {"v": list(phrases)},
        )
        return {cid: float(s) for cid, s in rows if float(s) >= min_similarity}
