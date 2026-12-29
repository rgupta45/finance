"""Duplicate detection and clustering (D-033, LLD 5.1 `Deduper`).

Two stages:
  1. Exact: SHA-256 over normalized title | body | company | published date (UTC).
  2. Near: MinHash (datasketch, 128 permutations) over 5-word shingles, LSH-indexed, among
     clusters of the same company first seen within the last 48 hours.

A near-duplicate is merged only if its similarity is at least 0.8 AND its facts agree:
  - for each kind of figure (money, percent, ...), it's a conflict when both sides have a
    value the other lacks ("$2B" vs "$20B"); likewise for named entities. Conflict: no merge.
  - if it only adds figures or names, it's an UPDATE (published, can re-alert);
  - otherwise it's a DUPLICATE.
When unsure, don't merge: a missed merge costs a duplicate alert, a wrong one hides a story.
Texts under 12 words never merge on similarity, and never on the fingerprint alone unless
their links match too ("Trading halted" twice in a day can be two halts).

The index is in memory per process (stream and worker each keep one) and is rebuilt at
startup from the last 48 hours of clusters (`ClusterIndex.load`). Nothing here touches the
database; the pipeline persists the decisions.
"""

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from uuid import UUID, uuid4

import numpy as np
from datasketch import MinHash, MinHashLSH

from finance.ingest.base import ExtractedNumber, NormalizedEvent
from finance.ingest.normalize import canonical_ticker, clean_url, normalize_text, tokens

NUM_PERM = 128
SHINGLE_WORDS = 5
SIMILARITY = 0.8
WINDOW = timedelta(hours=48)
MIN_TOKENS = 12
_SEED = 1  # seed and scheme are fixed, so stored signatures stay comparable across
_SCHEME = "affine32"  # processes, restarts and datasketch upgrades

Fact = tuple[str, float | str]  # (kind, value): ("money", 2e9) or ("entity", "NVDA")


class Decision(StrEnum):
    NEW = "new"
    DUPLICATE = "duplicate"
    UPDATE = "update"


@dataclass(frozen=True)
class ClusterDecision:
    decision: Decision
    cluster_id: UUID
    similarity: float | None = None  # None for exact-fingerprint hits and new clusters
    new_facts: frozenset[Fact] = frozenset()


@dataclass
class Cluster:
    cluster_id: UUID
    company_id: UUID | None
    first_received_at: datetime
    minhash: MinHash | None  # None for short texts: they never merge on similarity
    facts: set[Fact] = field(default_factory=set)
    fingerprints: set[bytes] = field(default_factory=set)
    url_fingerprints: set[bytes] = field(default_factory=set)


def fingerprint(ev: NormalizedEvent, company_id: UUID | None) -> bytes:
    """SHA-256 of normalized title | body | company | published date (D-033)."""
    when = ev.published_at or ev.received_at
    parts = [
        normalize_text(ev.title),
        normalize_text(ev.body),
        str(company_id) if company_id else "",
        when.astimezone(UTC).date().isoformat(),  # NormalizedEvent guarantees tz-aware
    ]
    return hashlib.sha256("\x1f".join(parts).encode()).digest()


def url_fingerprint(url: str | None) -> bytes | None:
    cleaned = clean_url(url)
    return hashlib.sha256(cleaned.encode()).digest() if cleaned else None


def entities(ev: NormalizedEvent) -> list[str]:
    """What the event names: its entities and stated tickers, as stored in events.entities.

    Tickers are put in the stored form (BRK.B), so one company spelled two ways by two
    sources is one fact, not a conflict that would keep their copies from merging.
    """
    names = {e.strip().upper() for e in ev.entities if e.strip()}
    names |= {canonical_ticker(t) for t in ev.tickers if t.strip()}
    return sorted(names)


def facts_from(numbers: Iterable[ExtractedNumber], names: Iterable[str]) -> set[Fact]:
    out: set[Fact] = {n.key() for n in numbers}
    out.update(("entity", n.upper()) for n in names)
    return out


def facts(ev: NormalizedEvent) -> set[Fact]:
    return facts_from(ev.numbers, entities(ev))


def _words(ev: NormalizedEvent) -> list[str]:
    return tokens(f"{ev.title or ''} {ev.body or ''}")


def minhash_of(words: list[str]) -> MinHash | None:
    if len(words) < SHINGLE_WORDS:
        return None
    mh = MinHash(num_perm=NUM_PERM, seed=_SEED, scheme=_SCHEME)
    for i in range(len(words) - SHINGLE_WORDS + 1):
        mh.update(" ".join(words[i : i + SHINGLE_WORDS]).encode())
    return mh


def signature(ev: NormalizedEvent) -> MinHash | None:
    """The event's MinHash, or None for a short text (those never merge on similarity)."""
    words = _words(ev)
    return None if len(words) < MIN_TOKENS else minhash_of(words)


def minhash_to_bytes(mh: MinHash | None) -> bytes:
    return b"" if mh is None else np.asarray(mh.hashvalues, dtype=np.uint64).tobytes()


def minhash_from_bytes(data: bytes) -> MinHash | None:
    if not data:
        return None
    return MinHash(
        num_perm=NUM_PERM,
        seed=_SEED,
        scheme=_SCHEME,
        hashvalues=np.frombuffer(data, dtype=np.uint64),
    )


def _conflicts(new: set[Fact], old: set[Fact]) -> bool:
    """True if, for some kind, each side has a value the other lacks."""
    for kind in {k for k, _ in new | old}:
        mine = {v for k, v in new if k == kind}
        theirs = {v for k, v in old if k == kind}
        if mine - theirs and theirs - mine:
            return True
    return False


class ClusterIndex:
    """The 48-hour working set of clusters, with an LSH index for near-duplicate lookup."""

    def __init__(self) -> None:
        self._clusters: dict[UUID, Cluster] = {}
        self._by_fp: dict[bytes, list[UUID]] = {}  # oldest cluster first
        self._lsh = MinHashLSH(threshold=SIMILARITY, num_perm=NUM_PERM)

    def __len__(self) -> int:
        return len(self._clusters)

    def get(self, cluster_id: UUID) -> Cluster | None:
        return self._clusters.get(cluster_id)

    def add(self, cluster: Cluster) -> None:
        if cluster.cluster_id in self._clusters:
            return
        self._clusters[cluster.cluster_id] = cluster
        for fp in cluster.fingerprints:
            self._index_fp(fp, cluster.cluster_id)
        if cluster.minhash is not None:
            self._lsh.insert(str(cluster.cluster_id), cluster.minhash)

    def _index_fp(self, fp: bytes, cluster_id: UUID) -> None:
        ids = self._by_fp.setdefault(fp, [])
        if cluster_id not in ids:
            ids.append(cluster_id)

    def load(self, clusters: Iterable[Cluster]) -> None:
        for cluster in clusters:
            self.add(cluster)

    def prune(self, now: datetime) -> int:
        """Forget clusters first seen more than 48 hours ago. Returns how many."""
        old = [c for c in self._clusters.values() if now - c.first_received_at > WINDOW]
        for c in old:
            del self._clusters[c.cluster_id]
            if c.minhash is not None:
                self._lsh.remove(str(c.cluster_id))
        if old:
            gone = {c.cluster_id for c in old}
            kept = {fp: [c for c in ids if c not in gone] for fp, ids in self._by_fp.items()}
            self._by_fp = {fp: ids for fp, ids in kept.items() if ids}
        return len(old)

    def decide(
        self, ev: NormalizedEvent, fp: bytes, url_fp: bytes | None, company_id: UUID | None
    ) -> ClusterDecision:
        """Where `ev` belongs. Pure with respect to the index: call `apply` after storing."""
        words = _words(ev)
        short = len(words) < MIN_TOKENS
        ev_facts = facts(ev)

        for hit in self._by_fp.get(fp, ()):
            if not short or (url_fp is not None and url_fp in self._clusters[hit].url_fingerprints):
                return ClusterDecision(Decision.DUPLICATE, hit)

        if not short:
            mh = minhash_of(words)
            best: tuple[float, Cluster] | None = None
            if mh is not None:
                for key in self._lsh.query(mh):
                    cand = self._clusters.get(UUID(key))
                    if cand is None or cand.minhash is None or cand.company_id != company_id:
                        continue
                    if abs(ev.received_at - cand.first_received_at) > WINDOW:
                        continue
                    sim = float(mh.jaccard(cand.minhash))
                    if sim < SIMILARITY or _conflicts(ev_facts, cand.facts):
                        continue
                    if best is None or sim > best[0]:
                        best = (sim, cand)
            if best is not None:
                sim, cand = best
                added = frozenset(ev_facts - cand.facts)
                decision = Decision.UPDATE if added else Decision.DUPLICATE
                return ClusterDecision(decision, cand.cluster_id, sim, added)

        return ClusterDecision(Decision.NEW, uuid4())

    def apply(
        self,
        decision: ClusterDecision,
        ev: NormalizedEvent,
        fp: bytes,
        url_fp: bytes | None,
        company_id: UUID | None,
    ) -> Cluster:
        """Record a stored decision in the index. Returns the (new or updated) cluster."""
        if decision.decision is Decision.NEW:
            cluster = Cluster(
                cluster_id=decision.cluster_id,
                company_id=company_id,
                first_received_at=ev.received_at,
                minhash=signature(ev),
                facts=facts(ev),
            )
            cluster.fingerprints.add(fp)
            if url_fp is not None:
                cluster.url_fingerprints.add(url_fp)
            self.add(cluster)
            return cluster
        cluster = self._clusters[decision.cluster_id]
        cluster.facts |= facts(ev)
        cluster.fingerprints.add(fp)
        self._index_fp(fp, cluster.cluster_id)
        if url_fp is not None:
            cluster.url_fingerprints.add(url_fp)
        return cluster
