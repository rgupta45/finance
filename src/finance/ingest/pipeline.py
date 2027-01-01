"""From normalized events to stored, matched, de-duplicated events (LLD 5.1 `IngestPipeline`).

For each event, in one transaction:
  1. match companies (`CompanyMatcher`);
  2. decide its cluster (`ClusterIndex.decide`); if the in-memory index finds nothing, an
     exact fingerprint already stored by another process in the last 48 hours still counts;
  3. insert the event (idempotent on (source, source_item_id): a redelivered item is a
     no-op), its company links, and create or extend the cluster.
The in-memory index is updated only after the commit, so a rolled-back event leaves no trace.

Each process (stream, worker) keeps its own index, rebuilt from the database at start
(`load_index`). Two processes can open separate clusters for one story at the same moment;
the cost is a duplicate alert, never a lost event.

Callers report a batch with `ingest`, which also feeds source health. Events are only
ever inserted: app_rw can't update or delete them (migration 0004).
"""

import json
import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from finance.core.db import shared_session
from finance.core.logging import correlation_id
from finance.core.settings import get_setting
from finance.ingest import health
from finance.ingest.base import ExtractedNumber, NormalizedEvent
from finance.ingest.dedupe import (
    MIN_TOKENS,
    WINDOW,
    Cluster,
    ClusterDecision,
    ClusterIndex,
    Decision,
    entities,
    facts_from,
    fingerprint,
    minhash_from_bytes,
    minhash_to_bytes,
    signature,
    title_key,
    url_fingerprint,
)
from finance.ingest.matching import (
    LINK_THRESHOLD,
    TRIGRAM_MIN,
    CompanyMatch,
    CompanyMatcher,
    SqlCompanyRepository,
)
from finance.ingest.normalize import tokens
from finance.ingest.sources import DISTINCT_ITEM_SOURCES

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class IngestResult:
    event_id: UUID | None  # None when the item had been stored before (redelivery)
    cluster_id: UUID | None
    decision: Decision | None
    matches: tuple[CompanyMatch, ...]

    @property
    def stored(self) -> bool:
        return self.event_id is not None


# A story's company is its first member's best linked match, read now rather than from
# event_cluster.company_id: that column keeps what ingest chose then, and a match moved to
# review since (D-148: trigram links) must not keep deciding which copies merge.
_LOAD_CLUSTERS = """
SELECT c.cluster_id, c.first_received_at, c.minhash, c.sources,
       (array_agg(top.company_id) FILTER (WHERE e.event_id = c.first_event_id))[1]
         AS company_id,
       array_agg(e.title) AS titles,
       array_remove(array_agg(top.company_id), NULL) AS companies,
       array_agg(e.fingerprint) AS fps,
       array_remove(array_agg(e.url_fingerprint), NULL) AS url_fps,
       jsonb_agg(e.numbers) AS numbers,
       jsonb_agg(e.entities) AS entities
FROM events.event_cluster c JOIN events.event e ON e.cluster_id = c.cluster_id
LEFT JOIN LATERAL (
  -- each member's company as ingest chose it: its best linked match
  SELECT ec.company_id FROM events.event_company ec
  WHERE ec.event_id = e.event_id AND ec.status = 'linked'
  ORDER BY ec.confidence DESC, ec.company_id::text LIMIT 1
) top ON true
WHERE c.first_received_at > :since
  AND (CAST(:id AS uuid) IS NULL OR c.cluster_id = CAST(:id AS uuid))
GROUP BY c.cluster_id
"""


async def _clusters(
    session: AsyncSession, since: datetime, cluster_id: UUID | None = None
) -> list[Cluster]:
    out: list[Cluster] = []
    params = {"since": since, "id": cluster_id}
    for row in await session.execute(text(_LOAD_CLUSTERS), params):
        numbers = [ExtractedNumber(**n) for batch in row.numbers for n in batch]
        names = [name for batch in row.entities for name in batch]
        out.append(
            Cluster(
                cluster_id=row.cluster_id,
                company_id=row.company_id,
                first_received_at=row.first_received_at,
                minhash=minhash_from_bytes(bytes(row.minhash)),
                facts=facts_from(numbers, names),
                fingerprints={bytes(f) for f in row.fps},
                url_fingerprints={bytes(f) for f in row.url_fps},
                title_keys={k for k in map(title_key, row.titles) if k is not None},
                sources=set(row.sources),
                companies=set(row.companies),
            )
        )
    return out


class IngestPipeline:
    def __init__(self, engine: AsyncEngine | None = None, index: ClusterIndex | None = None):
        self._engine = engine
        self.index = index or ClusterIndex()

    async def load_index(self, now: datetime | None = None) -> int:
        """Rebuild the in-memory index from clusters first seen in the last 48 hours.

        First, trigram matches still `linked` among the last day's events go to review
        (D-148). This code never writes them, but during a deploy the previous version keeps
        ingesting for a few seconds after migration 0005 has moved the stored ones.
        """
        now = now or datetime.now(UTC)
        async with shared_session(self._engine) as session:
            await session.execute(
                text(
                    "UPDATE events.event_company ec SET status = 'review' FROM events.event e "
                    "WHERE e.event_id = ec.event_id AND e.received_at > :since "
                    "AND ec.method = 'trigram' AND ec.status = 'linked'"
                ),
                {"since": now - timedelta(days=1)},
            )
            clusters = await _clusters(session, now - WINDOW)
        self.index.load(clusters)
        return len(clusters)

    async def ingest(self, source: str, events: Sequence[NormalizedEvent]) -> list[IngestResult]:
        """Store a batch from one source and report it to source health.

        One transaction per event, so one bad event doesn't lose the rest; its error is
        logged and counted against the source. Only events that went through (stored, or
        already stored) count as items, so a source whose every event fails isn't "alive".
        Health reporting never raises: if the database is down, that is logged and the
        batch goes on.
        """
        now = datetime.now(UTC)
        self.index.prune(now)
        results: list[IngestResult] = []
        done: list[NormalizedEvent] = []
        for ev in events:
            try:
                results.append(await self.process(ev))
                done.append(ev)
            except Exception as exc:
                log.exception("ingest failed for %s item %s", ev.source, ev.source_item_id)
                await self._report(health.record_error, source, f"{type(exc).__name__}: {exc}")
        if done:
            # Lag only for items stored now: after a restart a feed is read again from the
            # top, and the copies we already hold (hours old) would fake a slow source (D-148).
            lags = [
                int((ev.received_at - ev.published_at).total_seconds() * 1000)
                for ev, r in zip(done, results, strict=True)
                if r.stored and ev.published_at is not None and ev.received_at >= ev.published_at
            ]
            await self._report(health.record_items, source, len(done), lags)
        return results

    async def _report(self, fn: Callable[..., Awaitable[None]], *args: object) -> None:
        try:
            async with shared_session(self._engine) as session:
                await fn(session, *args)
        except Exception:
            log.exception("could not record source health for %s", args[0])

    async def process(self, ev: NormalizedEvent) -> IngestResult:
        ev = _without_nul(ev)
        async with shared_session(self._engine) as session:
            repo = SqlCompanyRepository(session)
            matcher = CompanyMatcher(
                repo,
                link_threshold=await get_setting(session, LINK_THRESHOLD.key),
                trigram_min=await get_setting(session, TRIGRAM_MIN.key),
            )
            matches = tuple(await matcher.match(ev))
            linked = [m for m in matches if m.status == "linked"]
            company_id = linked[0].company_id if linked else None

            fp, url_fp = fingerprint(ev, company_id), url_fingerprint(ev.url)
            decision = self.index.decide(ev, fp, url_fp, company_id)
            if decision.decision is Decision.NEW:
                decision = await self._stored_duplicate(session, ev, fp, url_fp) or decision

            event_id = await self._insert_event(session, ev, fp, url_fp, decision)
            if event_id is None:
                return IngestResult(None, None, None, matches)
            for m in matches:
                await session.execute(
                    text(
                        "INSERT INTO events.event_company "
                        "(event_id, company_id, confidence, method, status) "
                        "VALUES (:e, :c, :conf, :m, :s)"
                    ),
                    {
                        "e": event_id,
                        "c": m.company_id,
                        "conf": m.confidence,
                        "m": m.method.value,
                        "s": m.status,
                    },
                )
            await self._write_cluster(session, ev, event_id, decision, company_id)
        # Committed: now it's safe to remember.
        self.index.apply(decision, ev, fp, url_fp, company_id)
        return IngestResult(event_id, decision.cluster_id, decision.decision, matches)

    async def _stored_duplicate(
        self, session: AsyncSession, ev: NormalizedEvent, fp: bytes, url_fp: bytes | None
    ) -> ClusterDecision | None:
        """An exact copy another process stored in the last 48 hours (same short-text rule).

        A source that keeps its items apart (D-145) never matches its own earlier items.
        """
        short = len(tokens(f"{ev.title or ''} {ev.body or ''}")) < MIN_TOKENS
        distinct = ev.source in DISTINCT_ITEM_SOURCES
        if short and url_fp is None:
            return None
        row = (
            await session.execute(
                text(
                    "SELECT cluster_id FROM events.event WHERE fingerprint = :fp "
                    "AND received_at > :since AND (NOT :short OR url_fingerprint = :ufp) "
                    "AND NOT (:distinct AND source = :source) "
                    "ORDER BY received_at LIMIT 1"
                ),
                {
                    "fp": fp,
                    "since": ev.received_at - WINDOW,
                    "short": short,
                    "ufp": url_fp,
                    "distinct": distinct,
                    "source": ev.source,
                },
            )
        ).first()
        if row is None:
            return None
        if self.index.get(row.cluster_id) is None:
            found = await _clusters(session, ev.received_at - 2 * WINDOW, row.cluster_id)
            self.index.load(found)
        cluster = self.index.get(row.cluster_id)
        if cluster is None or not cluster.accepts(ev.source):
            return None
        return ClusterDecision(Decision.DUPLICATE, row.cluster_id)

    async def _insert_event(
        self,
        session: AsyncSession,
        ev: NormalizedEvent,
        fp: bytes,
        url_fp: bytes | None,
        decision: ClusterDecision,
    ) -> UUID | None:
        cid = correlation_id.get()
        row = (
            await session.execute(
                text(
                    "INSERT INTO events.event (source, source_item_id, kind, published_at, "
                    "received_at, title, body, url, numbers, entities, raw, fingerprint, "
                    "url_fingerprint, cluster_id, is_update, correlation_id) VALUES "
                    "(:source, :item, CAST(:kind AS events.kind), :published, :received, "
                    ":title, :body, :url, CAST(:numbers AS jsonb), CAST(:entities AS jsonb), "
                    "CAST(:raw AS jsonb), :fp, :ufp, :cluster, :is_update, :corr) "
                    "ON CONFLICT ON CONSTRAINT uq_event_source_item DO NOTHING "
                    "RETURNING event_id"
                ),
                {
                    "source": ev.source,
                    "item": ev.source_item_id,
                    "kind": ev.kind.value,
                    "published": ev.published_at,
                    "received": ev.received_at,
                    "title": ev.title,
                    "body": ev.body,
                    "url": ev.url,
                    "numbers": json.dumps([n.model_dump() for n in ev.numbers]),
                    "entities": json.dumps(entities(ev)),
                    "raw": json.dumps(ev.raw, default=str),
                    "fp": fp,
                    "ufp": url_fp,
                    "cluster": decision.cluster_id,
                    "is_update": decision.decision is Decision.UPDATE,
                    "corr": _as_uuid(cid),
                },
            )
        ).first()
        return None if row is None else row.event_id

    async def _write_cluster(
        self,
        session: AsyncSession,
        ev: NormalizedEvent,
        event_id: UUID,
        decision: ClusterDecision,
        company_id: UUID | None,
    ) -> None:
        if decision.decision is Decision.NEW:
            await session.execute(
                text(
                    "INSERT INTO events.event_cluster (cluster_id, company_id, first_event_id, "
                    "first_source, first_received_at, last_received_at, sources, minhash) "
                    "VALUES (:id, :company, :event, :source, :at, :at, ARRAY[:source], :mh)"
                ),
                {
                    "id": decision.cluster_id,
                    "company": company_id,
                    "event": event_id,
                    "source": ev.source,
                    "at": ev.received_at,
                    "mh": minhash_to_bytes(signature(ev)),
                },
            )
            return
        await session.execute(
            text(
                "UPDATE events.event_cluster SET "
                "last_received_at = greatest(last_received_at, :at), "
                "sources = CASE WHEN :source = ANY(sources) THEN sources "
                "ELSE array_append(sources, CAST(:source AS text)) END, "
                "source_count = cardinality(CASE WHEN :source = ANY(sources) THEN sources "
                "ELSE array_append(sources, CAST(:source AS text)) END) "
                "WHERE cluster_id = :id"
            ),
            {
                "id": decision.cluster_id,
                "at": ev.received_at,
                "source": ev.source,
            },
        )


def _strip_nul(value: Any) -> Any:
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, list):
        return [_strip_nul(v) for v in value]
    if isinstance(value, dict):
        return {_strip_nul(k): _strip_nul(v) for k, v in value.items()}
    return value


def _without_nul(ev: NormalizedEvent) -> NormalizedEvent:
    """PostgreSQL text and jsonb can't hold NUL characters; scraped text sometimes has them."""
    fields = ("title", "body", "url", "entities", "tickers", "ciks", "raw", "source_item_id")
    return ev.model_copy(update={f: _strip_nul(getattr(ev, f)) for f in fields})


def _as_uuid(value: str | None) -> UUID:
    if value:
        try:
            return UUID(value)
        except ValueError:
            pass
    return uuid.uuid4()
