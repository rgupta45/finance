"""Company master: keep ref.company / listing / identifier / alias in step with the SEC
ticker list and OpenFIGI (C2 section 4.1, D-019, D-021, D-141).

Point in time: nothing is deleted.
  - A listing that disappears, or whose ticker moves to another company, is closed
    (`valid_to` = the day we noticed); the new one is opened with `valid_from` = that day.
    `valid_from` is the day we first saw a listing, not its real listing date.
  - A company with no listing left becomes `delisted`, and `active` again if one returns.
  - A renamed company keeps its old aliases (old names still appear in news) and gains new.
  - The CIK is the company's identity: one identifier row per company, never changed.
  - FIGIs are closed only when every listing of the company was looked up successfully,
    so a failed lookup never removes a good identifier.

Planning is pure (`plan_sync`, `plan_figi`) and unit-tested; applying is SQL in one
transaction, serialized by an advisory lock. A run manages only the exchanges it is given,
so it never touches listings it knows nothing about. Within those exchanges it manages the
listings of companies it knows by CIK. A fund added from the SEC fund file (D-147) has no
CIK, so its listing is left alone, unless the SEC list gives that exchange and ticker to a
company: the company list wins, and the fund's listing is closed.

Guard: if the SEC file lists far fewer listings than we hold (a truncated download, a
format change), the refresh refuses to run rather than delisting half the market.
"""

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from finance.core.settings import REGISTRY, Scope, SettingDef
from finance.ingest.adapters.openfigi import FigiQuery, FigiResult
from finance.ingest.adapters.sec_tickers import SecListing, alias_variants, companies

log = logging.getLogger(__name__)

_INSTALLATION: frozenset[Scope] = frozenset({"installation"})
MIN_KEEP_RATIO = REGISTRY.register(
    SettingDef(
        "ref.sec_min_keep_ratio",
        float,
        0.9,
        _INSTALLATION,
        "Refuse an SEC refresh that lists fewer than this share of the listings we hold.",
    )
)
UNMAPPED_PER_RUN = REGISTRY.register(
    SettingDef(
        "ref.openfigi_unmapped_per_run",
        int,
        1000,
        _INSTALLATION,
        "Companies without a FIGI looked up per OpenFIGI run, besides watched ones (0 = none).",
    )
)
GUARD_MIN_HELD = 100  # below this many held listings the ratio guard doesn't apply
CURRENCY = "USD"
FIGI_SCHEMES = ("figi_composite", "figi_share_class")
LOCK_KEY = "ref.company_master"


class RefreshRefused(RuntimeError):
    pass


@dataclass(frozen=True)
class HeldListing:
    listing_id: UUID
    company_id: UUID
    ticker: str
    mic: str


@dataclass(frozen=True)
class HeldCompany:
    company_id: UUID
    name: str
    status: str


@dataclass
class SyncPlan:
    new_companies: dict[str, UUID] = field(default_factory=dict)  # cik -> new id
    names: dict[UUID, str] = field(default_factory=dict)  # new and renamed companies
    renamed: set[UUID] = field(default_factory=set)
    close: list[UUID] = field(default_factory=list)  # listing ids
    open: list[tuple[UUID, str, str]] = field(default_factory=list)  # company, ticker, MIC
    delist: set[UUID] = field(default_factory=set)
    reactivate: set[UUID] = field(default_factory=set)
    aliases: list[tuple[UUID, str, float]] = field(default_factory=list)
    taken_over: int = 0  # fund listings closed because a company now holds the pair (D-147)

    def counts(self) -> dict[str, int]:
        return {
            "new_companies": len(self.new_companies),
            "renamed": len(self.renamed),
            "closed": len(self.close),
            "opened": len(self.open),
            "delisted": len(self.delist),
            "reactivated": len(self.reactivate),
            "taken_over": self.taken_over,
        }


def plan_sync(
    listings: Sequence[SecListing],
    by_cik: dict[str, HeldCompany],
    held: Sequence[HeldListing],
    managed_mics: Iterable[str],
    taken: dict[tuple[str, str], UUID] | None = None,
) -> SyncPlan:
    """What to change so the held listings on `managed_mics` match the SEC file.

    `held` is the current listings of companies known by CIK. `taken` maps the current
    (exchange, ticker) pairs held by other companies (funds, D-147) to their listing ids.
    Only one current listing may hold a pair, so a pair the SEC file gives to a company
    closes the fund's listing first.
    """
    mics = set(managed_mics)
    plan = SyncPlan()
    names = companies(listings)
    company_of: dict[str, UUID] = {}
    for cik, name in names.items():
        found = by_cik.get(cik)
        if found is None:
            cid = uuid4()
            plan.new_companies[cik] = cid
            plan.names[cid] = name
        else:
            cid = found.company_id
            if found.name != name:
                plan.names[cid] = name
                plan.renamed.add(cid)
        company_of[cik] = cid
        plan.aliases += [(cid, text_, conf) for text_, conf in alias_variants(name).items()]

    wanted = {(x.mic, x.ticker): company_of[x.cik] for x in listings if x.mic in mics}
    held_here = [h for h in held if h.mic in mics]
    kept: set[tuple[str, str]] = set()
    for h in held_here:
        key = (h.mic, h.ticker)
        if wanted.get(key) == h.company_id and key not in kept:
            kept.add(key)
        else:
            plan.close.append(h.listing_id)
    taken = taken or {}
    for (mic, ticker), cid in wanted.items():
        if (mic, ticker) in kept:
            continue
        if (mic, ticker) in taken:
            plan.close.append(taken[(mic, ticker)])
            plan.taken_over += 1
        plan.open.append((cid, ticker, mic))

    remaining: dict[UUID, int] = {}
    for h in held_here:
        remaining.setdefault(h.company_id, 0)
    closed = set(plan.close)
    for h in held_here:
        if h.listing_id not in closed:
            remaining[h.company_id] += 1
    opened = {cid for cid, _, _ in plan.open}
    status = {c.company_id: c.status for c in by_cik.values()}
    plan.delist = {
        cid
        for cid, n in remaining.items()
        if n == 0 and cid not in opened and status.get(cid, "active") == "active"
    }
    plan.reactivate = {cid for cid in opened if status.get(cid, "active") != "active"}
    return plan


def check_guard(wanted: int, held: int, min_ratio: float) -> None:
    if held >= GUARD_MIN_HELD and wanted < held * min_ratio:
        raise RefreshRefused(
            f"SEC list has {wanted} listings against {held} held (below {min_ratio:.0%}); "
            "refusing to close the difference"
        )


async def _lock(session: AsyncSession) -> None:
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": LOCK_KEY}
    )


async def load_held(
    session: AsyncSession, mics: Iterable[str]
) -> tuple[dict[str, HeldCompany], list[HeldListing], dict[tuple[str, str], UUID]]:
    """Companies by CIK, their current listings on `mics`, and pairs others hold there."""
    rows = await session.execute(
        text(
            "SELECT i.value, c.company_id, c.name, c.status FROM ref.identifier i "
            "JOIN ref.company c USING (company_id) WHERE i.scheme = 'cik' "
            "AND i.valid_to IS NULL AND i.known_to IS NULL"
        )
    )
    by_cik = {r.value: HeldCompany(r.company_id, r.name, r.status) for r in rows}
    rows = await session.execute(
        text(
            "SELECT listing_id, company_id, ticker, exchange FROM ref.listing "
            "WHERE exchange = ANY(:m) AND valid_to IS NULL AND known_to IS NULL"
        ),
        {"m": sorted(set(mics))},
    )
    known = {c.company_id for c in by_cik.values()}
    held: list[HeldListing] = []
    taken: dict[tuple[str, str], UUID] = {}
    for r in rows:
        if r.company_id in known:
            held.append(HeldListing(r.listing_id, r.company_id, r.ticker, r.exchange))
        else:
            taken[(r.exchange, r.ticker)] = r.listing_id
    return by_cik, held, taken


async def _watched_among(session: AsyncSession, listing_ids: Sequence[UUID]) -> int:
    """How many of these listings someone watches (ids only, through auto_watchlist)."""
    result = await session.execute(
        text("SELECT count(*) FROM market.auto_watchlist() w WHERE w.listing_id = ANY(:i)"),
        {"i": list(listing_ids)},
    )
    return int(result.scalar_one())


async def upsert_aliases(
    session: AsyncSession, aliases: Sequence[tuple[UUID, str, float]], source: str
) -> None:
    # One row per (company, text): ON CONFLICT DO UPDATE can't touch a row twice.
    best: dict[tuple[UUID, str], float] = {}
    for cid, text_norm, conf in aliases:
        best[(cid, text_norm)] = max(conf, best.get((cid, text_norm), 0.0))
    aliases = [(cid, t, c) for (cid, t), c in best.items()]
    if not aliases:
        return
    await session.execute(
        text(
            "INSERT INTO ref.alias (company_id, text_norm, source, confidence) "
            "SELECT * FROM unnest(CAST(:c AS uuid[]), CAST(:t AS text[]), "
            "CAST(:s AS text[]), CAST(:f AS numeric[])) "
            "ON CONFLICT (company_id, text_norm, source) DO UPDATE "
            "SET confidence = EXCLUDED.confidence "
            "WHERE ref.alias.confidence IS DISTINCT FROM EXCLUDED.confidence"
        ),
        {
            "c": [a[0] for a in aliases],
            "t": [a[1] for a in aliases],
            "s": [source] * len(aliases),
            "f": [a[2] for a in aliases],
        },
    )


async def apply_sync(
    session: AsyncSession,
    listings: Sequence[SecListing],
    managed_mics: Iterable[str],
    today: date,
    *,
    min_keep_ratio: float = MIN_KEEP_RATIO.default,
) -> dict[str, int]:
    """Bring the company master in line with `listings`. Idempotent; returns counts."""
    mics = set(managed_mics)
    await _lock(session)
    by_cik, held, taken = await load_held(session, mics)
    check_guard(sum(1 for x in listings if x.mic in mics), len(held), min_keep_ratio)
    plan = plan_sync(listings, by_cik, held, mics, taken)
    if plan.taken_over:
        log.warning(
            "%d fund listing(s) closed: the SEC company list gives their ticker to a company",
            plan.taken_over,
        )

    if plan.new_companies:
        ids = list(plan.new_companies.values())
        await session.execute(
            text(
                "INSERT INTO ref.company (company_id, name) "
                "SELECT * FROM unnest(CAST(:i AS uuid[]), CAST(:n AS text[]))"
            ),
            {"i": ids, "n": [plan.names[i] for i in ids]},
        )
        await session.execute(
            text(
                "INSERT INTO ref.identifier (company_id, scheme, value, valid_from) "
                "SELECT c, 'cik', v, :d FROM unnest(CAST(:i AS uuid[]), CAST(:v AS text[])) "
                "AS t(c, v)"
            ),
            {"i": ids, "v": list(plan.new_companies), "d": today},
        )
    if plan.renamed:
        ids = sorted(plan.renamed)
        await session.execute(
            text(
                "UPDATE ref.company c SET name = t.n FROM unnest(CAST(:i AS uuid[]), "
                "CAST(:n AS text[])) AS t(i, n) WHERE c.company_id = t.i"
            ),
            {"i": ids, "n": [plan.names[i] for i in ids]},
        )
    if plan.close:
        await session.execute(
            text(
                "UPDATE ref.listing SET valid_to = :d WHERE listing_id = ANY(:i) "
                "AND valid_to IS NULL"
            ),
            {"i": plan.close, "d": today},
        )
        watched_closed = await _watched_among(session, plan.close)
    else:
        watched_closed = 0
    if plan.open:
        await session.execute(
            text(
                "INSERT INTO ref.listing (company_id, ticker, exchange, currency, valid_from) "
                "SELECT c, t, m, :cur, :d FROM unnest(CAST(:c AS uuid[]), "
                "CAST(:t AS text[]), CAST(:m AS text[])) AS x(c, t, m)"
            ),
            {
                "c": [o[0] for o in plan.open],
                "t": [o[1] for o in plan.open],
                "m": [o[2] for o in plan.open],
                "cur": CURRENCY,
                "d": today,
            },
        )
    for status, ids_ in (("delisted", plan.delist), ("active", plan.reactivate)):
        if ids_:
            await session.execute(
                text("UPDATE ref.company SET status = :s WHERE company_id = ANY(:i)"),
                {"s": status, "i": sorted(ids_)},
            )
    await upsert_aliases(session, plan.aliases, "sec")
    counts = plan.counts()
    counts["listings"] = sum(1 for x in listings if x.mic in mics)
    counts["watched_closed"] = watched_closed
    if watched_closed:
        # The refresh has no user scope, so it can't move users' watch-list rows (RLS);
        # they keep pointing at the closed listing until re-added (D-141).
        log.warning(
            "%d watched listing(s) closed by the SEC refresh; owners must re-add them",
            watched_closed,
        )
    return counts


# ---- OpenFIGI ---------------------------------------------------------------------------


@dataclass
class FigiPlan:
    add: list[tuple[UUID, str, str]] = field(default_factory=list)  # company, scheme, value
    close: list[tuple[UUID, str, str]] = field(default_factory=list)
    aliases: list[tuple[UUID, str, float]] = field(default_factory=list)


def plan_figi(
    listings: Sequence[tuple[UUID, FigiQuery]],
    results: dict[FigiQuery, FigiResult | None],
    held: dict[UUID, set[tuple[str, str]]],
) -> FigiPlan:
    """Identifier changes per company. `held`: company -> current (scheme, value)."""
    plan = FigiPlan()
    wanted: dict[UUID, set[tuple[str, str]]] = {}
    complete: dict[UUID, bool] = {}
    for cid, q in listings:
        r = results.get(q)
        wanted.setdefault(cid, set())
        complete[cid] = complete.get(cid, True) and r is not None
        if r is None:
            continue
        wanted[cid].add(("figi_composite", r.composite_figi or r.figi))
        if r.share_class_figi:
            wanted[cid].add(("figi_share_class", r.share_class_figi))
        if r.name:
            plan.aliases += [(cid, t, c) for t, c in alias_variants(r.name).items()]
    for cid, want in wanted.items():
        have = held.get(cid, set())
        plan.add += [(cid, s, v) for s, v in sorted(want - have)]
        if complete[cid]:
            plan.close += [(cid, s, v) for s, v in sorted(have - want)]
    return plan


async def figi_targets(session: AsyncSession, unmapped_limit: int) -> list[tuple[UUID, FigiQuery]]:
    """Every current listing of watched companies, plus companies with no FIGI yet."""
    rows = await session.execute(
        text(
            "WITH watched AS ("
            "  SELECT DISTINCT l.company_id FROM market.auto_watchlist() w "
            "  JOIN ref.listing l ON l.listing_id = w.listing_id), "
            "unmapped AS ("
            "  SELECT c.company_id FROM ref.company c WHERE c.status = 'active' "
            "  AND NOT EXISTS (SELECT 1 FROM ref.identifier i WHERE i.company_id = c.company_id "
            "    AND i.scheme = 'figi_composite' AND i.valid_to IS NULL AND i.known_to IS NULL) "
            "  AND EXISTS (SELECT 1 FROM ref.listing l2 WHERE l2.company_id = c.company_id "
            "    AND l2.valid_to IS NULL AND l2.known_to IS NULL) "
            "  ORDER BY random() LIMIT :n) "
            "SELECT l.company_id, l.ticker, l.exchange FROM ref.listing l "
            "WHERE l.valid_to IS NULL AND l.known_to IS NULL AND l.company_id IN "
            "(SELECT company_id FROM watched UNION SELECT company_id FROM unmapped) "
            "ORDER BY l.company_id, l.ticker"
        ),
        {"n": max(0, unmapped_limit)},
    )
    return [(r.company_id, FigiQuery(r.ticker, r.exchange)) for r in rows]


async def apply_figi(
    session: AsyncSession,
    listings: Sequence[tuple[UUID, FigiQuery]],
    results: dict[FigiQuery, FigiResult | None],
    today: date,
) -> dict[str, int]:
    await _lock(session)
    ids = sorted({cid for cid, _ in listings})
    held: dict[UUID, set[tuple[str, str]]] = {}
    rows = await session.execute(
        text(
            "SELECT company_id, scheme, value FROM ref.identifier WHERE company_id = ANY(:i) "
            "AND scheme = ANY(:s) AND valid_to IS NULL AND known_to IS NULL"
        ),
        {"i": ids, "s": list(FIGI_SCHEMES)},
    )
    for r in rows:
        held.setdefault(r.company_id, set()).add((r.scheme, r.value))
    plan = plan_figi(listings, results, held)
    if plan.close:
        await session.execute(
            text(
                "UPDATE ref.identifier i SET valid_to = :d FROM unnest(CAST(:c AS uuid[]), "
                "CAST(:s AS text[]), CAST(:v AS text[])) AS t(c, s, v) "
                "WHERE i.company_id = t.c AND i.scheme = t.s AND i.value = t.v "
                "AND i.valid_to IS NULL AND i.known_to IS NULL"
            ),
            {
                "c": [x[0] for x in plan.close],
                "s": [x[1] for x in plan.close],
                "v": [x[2] for x in plan.close],
                "d": today,
            },
        )
    if plan.add:
        await session.execute(
            text(
                "INSERT INTO ref.identifier (company_id, scheme, value, valid_from) "
                "SELECT c, s, v, :d FROM unnest(CAST(:c AS uuid[]), CAST(:s AS text[]), "
                "CAST(:v AS text[])) AS t(c, s, v)"
            ),
            {
                "c": [x[0] for x in plan.add],
                "s": [x[1] for x in plan.add],
                "v": [x[2] for x in plan.add],
                "d": today,
            },
        )
    await upsert_aliases(session, plan.aliases, "openfigi")
    found = sum(1 for _, q in listings if results.get(q) is not None)
    return {
        "looked_up": len(listings),
        "found": found,
        "added": len(plan.add),
        "closed": len(plan.close),
    }
