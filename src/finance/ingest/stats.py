"""First-reporter statistics: which source brings each story first, and how far behind the
others are (C1 section 2, D-043's 3-month budget review, D-144).

Counted over clusters first seen in the period, by our receive time (`received_at`): what
matters is when *we* had the story, and publishers' own clocks disagree. A story only one
source carried says nothing about speed, so "first" and lags use shared clusters only.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True)
class SourceStats:
    source: str
    clusters: int  # stories this source carried
    shared: int  # ... that at least one other source also carried
    first: int  # ... of those, how many it had first (ties count for each)
    median_lag_s: float | None  # when not first: how far behind the first arrival
    p90_lag_s: float | None

    @property
    def first_share(self) -> float | None:
        return self.first / self.shared if self.shared else None


_QUERY = """
WITH per AS (
  SELECT e.cluster_id, e.source, min(e.received_at) AS got_at
  FROM events.event e
  JOIN events.event_cluster c ON c.cluster_id = e.cluster_id
  WHERE c.first_received_at >= :since AND c.first_received_at < :until
  GROUP BY e.cluster_id, e.source
), story AS (
  SELECT cluster_id, count(*) AS n_sources, min(got_at) AS first_at
  FROM per GROUP BY cluster_id
)
SELECT p.source,
  count(*) AS clusters,
  count(*) FILTER (WHERE s.n_sources > 1) AS shared,
  count(*) FILTER (WHERE s.n_sources > 1 AND p.got_at = s.first_at) AS first,
  percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM p.got_at - s.first_at))
    FILTER (WHERE s.n_sources > 1 AND p.got_at > s.first_at) AS median_lag_s,
  percentile_cont(0.9) WITHIN GROUP (ORDER BY extract(epoch FROM p.got_at - s.first_at))
    FILTER (WHERE s.n_sources > 1 AND p.got_at > s.first_at) AS p90_lag_s
FROM per p JOIN story s ON s.cluster_id = p.cluster_id
GROUP BY p.source
ORDER BY p.source
"""


async def first_reporter(
    session: AsyncSession, since: datetime, until: datetime
) -> list[SourceStats]:
    rows = await session.execute(text(_QUERY), {"since": since, "until": until})
    return [
        SourceStats(
            source=r.source,
            clusters=int(r.clusters),
            shared=int(r.shared),
            first=int(r.first),
            median_lag_s=None if r.median_lag_s is None else float(r.median_lag_s),
            p90_lag_s=None if r.p90_lag_s is None else float(r.p90_lag_s),
        )
        for r in rows
    ]


def format_table(stats: list[SourceStats]) -> list[str]:
    """Plain-text lines for the CLI."""

    def minutes(seconds: float | None) -> str:
        return "-" if seconds is None else f"{seconds / 60:.1f}"

    lines = [f"{'source':<22} {'stories':>7} {'shared':>6} {'first':>5} {'first%':>6} "
             f"{'lag p50 min':>11} {'lag p90 min':>11}"]  # fmt: skip
    for s in stats:
        share = "-" if s.first_share is None else f"{100 * s.first_share:.0f}"
        lines.append(
            f"{s.source:<22} {s.clusters:>7} {s.shared:>6} {s.first:>5} {share:>6} "
            f"{minutes(s.median_lag_s):>11} {minutes(s.p90_lag_s):>11}"
        )
    return lines
