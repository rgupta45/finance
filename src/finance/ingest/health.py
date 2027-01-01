"""Source health: is each feed alive, slow or failing? (LLD 7.2, D-126 silent-source alarm)

Each source registers a `HeartbeatRule` at import time. Adapters report every batch of
items (`record_items`) and every failure (`record_error`); a periodic job (`evaluate`)
moves each source between ok, degraded and silent and reports the changes.

  - Counters cover a tumbling one-hour window. When a window closes, its median lag feeds
    a slow-moving baseline (EWMA), so "slow" means slow for that source (D-148):
      - the first baseline comes from a window with at least 10 lag samples;
      - after that a window counts for at most 3x the baseline, so one bad hour can't
        blind the alarm;
      - a baseline below 1 minute counts as 1 minute (for the cap and the alarm), so a
        near-instant source doesn't alarm on seconds and a 0 ms baseline can still rise.
  - silent: inside the rule's active window, no item for longer than `max_silence_s`.
    Silence is counted from the later of the last item and the window's opening (or the
    process start, for a source that has never produced anything), so a feed isn't
    "silent" at 09:30:01 because it was quiet overnight.
  - degraded: error rate above 20% with at least 5 attempts in the window, or median lag
    above 3x the baseline.
  - A silent source becomes ok as soon as an item arrives, and only then: its window
    closing doesn't clear it.

The rules are pure functions over `HealthState`; `HealthStore` loads and saves the rows in
events.source_health. Error text is redacted and truncated before it is stored.
"""

import logging
from dataclasses import dataclass, replace
from datetime import UTC, datetime, time, timedelta
from statistics import median
from typing import Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from finance.core.calendar import NEW_YORK, PRE_MARKET_OPEN, regular_hours, session
from finance.core.logging import redact
from finance.ingest.base import HeartbeatRule
from finance.ingest.sources import SOURCE_RULES

log = logging.getLogger(__name__)

Status = Literal["ok", "degraded", "silent"]

WINDOW = timedelta(hours=1)
BASELINE_ALPHA = 0.2
ERROR_RATE_MAX = 0.2
ERROR_MIN_ATTEMPTS = 5
LAG_FACTOR = 3.0
MIN_BASELINE_SAMPLES = 10  # lag samples a window needs to set the first baseline
MIN_BASELINE_MS = 60_000  # a baseline counts as at least this much
ERROR_TEXT_MAX = 500
_ALWAYS = datetime.min.replace(tzinfo=UTC)

# Every process judges the same sources: the rules live in one module (ingest/sources.py)
# that the worker imports, not in the adapters, which only the stream process loads.
_RULES: dict[str, HeartbeatRule] = dict(SOURCE_RULES)
_STARTED = datetime.now(UTC)


def register_source(name: str, rule: HeartbeatRule) -> None:
    """Add a rule at run time (tests). Real sources go in ingest/sources.py."""
    existing = _RULES.get(name)
    if existing is not None and existing != rule:
        raise ValueError(f"source {name!r} registered twice with different rules")
    _RULES[name] = rule


def registered() -> dict[str, HeartbeatRule]:
    return dict(_RULES)


@dataclass(frozen=True)
class HealthState:
    source: str
    window_start: datetime
    status_since: datetime
    status: Status = "ok"
    last_item_at: datetime | None = None
    last_error_at: datetime | None = None
    last_error: str | None = None
    items_1h: int = 0  # successful answers: items received, or empty calls (on_alive)
    errors_1h: int = 0
    lag_samples_1h: int = 0  # items this hour that had a lag (published_at known)
    p50_lag_ms: int | None = None
    lag_baseline_ms: int | None = None

    @classmethod
    def new(cls, source: str, now: datetime) -> "HealthState":
        return cls(source=source, window_start=now, status_since=now)


@dataclass(frozen=True)
class Transition:
    source: str
    old: Status
    new: Status
    reason: str


def _roll(state: HealthState, now: datetime) -> HealthState:
    """Close the one-hour window if it has ended; fold its median lag into the baseline."""
    if now - state.window_start < WINDOW:
        return state
    baseline = state.lag_baseline_ms
    if state.p50_lag_ms is not None:
        if baseline is None:
            if state.lag_samples_1h >= MIN_BASELINE_SAMPLES:
                baseline = state.p50_lag_ms
        else:
            # One window counts for at most the alarm level (D-148): a single bad hour once
            # raised a baseline from minutes to hours, blinding the alarm for days. A lasting
            # slowdown still lifts it, by up to 40% an hour.
            sample = min(state.p50_lag_ms, LAG_FACTOR * max(baseline, MIN_BASELINE_MS))
            baseline = round(BASELINE_ALPHA * sample + (1 - BASELINE_ALPHA) * baseline)
    return replace(
        state,
        window_start=now,
        items_1h=0,
        errors_1h=0,
        lag_samples_1h=0,
        p50_lag_ms=None,
        lag_baseline_ms=baseline,
    )


def _set_status(state: HealthState, status: Status, now: datetime) -> HealthState:
    return state if state.status == status else replace(state, status=status, status_since=now)


def on_items(state: HealthState, now: datetime, count: int, lags_ms: list[int]) -> HealthState:
    """`count` items arrived. `lags_ms`: received minus published, for those that have both.

    The window's median lag is approximated by a count-weighted mean of batch medians.
    """
    state = _roll(state, now)
    if count <= 0:
        return state
    p50, samples = state.p50_lag_ms, state.lag_samples_1h
    if lags_ms:
        n, batch = len(lags_ms), median(lags_ms)
        if p50 is None or samples == 0:
            p50 = round(batch)
        else:
            p50 = round((p50 * samples + batch * n) / (samples + n))
        samples += n
    state = replace(
        state,
        items_1h=state.items_1h + count,
        lag_samples_1h=samples,
        last_item_at=now,
        p50_lag_ms=p50,
    )
    return _set_status(state, "ok", now) if state.status == "silent" else state


def on_alive(state: HealthState, now: datetime) -> HealthState:
    """The source answered (a poll succeeded, a stream is connected) but had nothing new.

    Counts as a sign of life: silence means a broken feed, not a quiet news day or an
    empty watch list. It also counts as one successful attempt (`items_1h`), so the error
    rate compares failures with all calls, not only the ones that brought items. Lag is
    untouched.
    """
    state = _roll(state, now)
    state = replace(state, last_item_at=now, items_1h=state.items_1h + 1)
    return _set_status(state, "ok", now) if state.status == "silent" else state


def on_error(state: HealthState, now: datetime, error: str) -> HealthState:
    state = _roll(state, now)
    return replace(
        state,
        errors_1h=state.errors_1h + 1,
        last_error_at=now,
        last_error=redact(error)[:ERROR_TEXT_MAX],
    )


def window_open(rule: HeartbeatRule, now: datetime) -> datetime | None:
    """When the rule's current active window opened, or None if it isn't active now."""
    if rule.window == "always":
        return _ALWAYS
    local = now.astimezone(NEW_YORK)
    if rule.window == "weekdays":
        if local.weekday() >= 5:
            return None
        return datetime.combine(local.date(), time(0), NEW_YORK).astimezone(UTC)
    part = session(now)
    if rule.window == "regular":
        hours = regular_hours(local.date())
        return hours[0] if part == "regular" and hours else None
    if part == "closed":
        return None
    return datetime.combine(local.date(), PRE_MARKET_OPEN, NEW_YORK).astimezone(UTC)


def judge(
    state: HealthState, rule: HeartbeatRule, now: datetime, started_at: datetime = _STARTED
) -> tuple[Status, str]:
    """The status the source should have now, and why."""
    opened = window_open(rule, now)
    if opened is not None:
        since = max(state.last_item_at or started_at, opened)
        quiet = (now - since).total_seconds()
        if quiet > rule.max_silence_s:
            return "silent", f"no item for {int(quiet)}s (limit {rule.max_silence_s}s)"
    elif state.status == "silent":
        # The window closing proves nothing: stay silent until an item arrives.
        return "silent", "still no item since going silent"
    attempts = state.items_1h + state.errors_1h
    if attempts >= ERROR_MIN_ATTEMPTS and state.errors_1h / attempts > ERROR_RATE_MAX:
        return "degraded", f"{state.errors_1h} errors in {attempts} attempts this hour"
    if (
        rule.lag_alarm
        and state.p50_lag_ms is not None
        and state.lag_baseline_ms is not None
        and state.p50_lag_ms > LAG_FACTOR * max(state.lag_baseline_ms, MIN_BASELINE_MS)
    ):
        return "degraded", f"median lag {state.p50_lag_ms}ms vs usual {state.lag_baseline_ms}ms"
    return "ok", ""


def evaluate(
    state: HealthState, rule: HeartbeatRule, now: datetime, started_at: datetime = _STARTED
) -> tuple[HealthState, Transition | None]:
    state = _roll(state, now)
    status, reason = judge(state, rule, now, started_at)
    if status == state.status:
        return state, None
    return _set_status(state, status, now), Transition(state.source, state.status, status, reason)


_SELECT = (
    "SELECT source, window_start, status_since, status, last_item_at, last_error_at, "
    "last_error, items_1h, errors_1h, lag_samples_1h, p50_lag_ms, lag_baseline_ms "
    "FROM events.source_health WHERE source = :s FOR UPDATE"
)


class HealthStore:
    """Reads and writes events.source_health. Row locks serialize concurrent reporters."""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def load(self, source: str, now: datetime) -> HealthState:
        await self._s.execute(
            text(
                "INSERT INTO events.source_health (source, window_start, status_since) "
                "VALUES (:s, :now, :now) ON CONFLICT (source) DO NOTHING"
            ),
            {"s": source, "now": now},
        )
        row = (
            await self._s.execute(
                text(_SELECT),
                {"s": source},
            )
        ).one()
        return HealthState(**row._asdict())

    async def save(self, state: HealthState) -> None:
        await self._s.execute(
            text(
                "UPDATE events.source_health SET window_start = :window_start, "
                "status_since = :status_since, status = :status, last_item_at = :last_item_at, "
                "last_error_at = :last_error_at, last_error = :last_error, "
                "items_1h = :items_1h, errors_1h = :errors_1h, lag_samples_1h = :lag_samples_1h, "
                "p50_lag_ms = :p50_lag_ms, "
                "lag_baseline_ms = :lag_baseline_ms WHERE source = :source"
            ),
            state.__dict__,
        )


async def record_items(
    session: AsyncSession,
    source: str,
    count: int,
    lags_ms: list[int],
    now: datetime | None = None,
) -> None:
    now = now or datetime.now(UTC)
    store = HealthStore(session)
    before = await store.load(source, now)
    after = on_items(before, now, count, lags_ms)
    if before.status == "silent" and after.status == "ok":
        log.info("source %s is back: items are arriving again", source)
    await store.save(after)


async def record_alive(session: AsyncSession, source: str, now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    store = HealthStore(session)
    before = await store.load(source, now)
    after = on_alive(before, now)
    if before.status == "silent" and after.status == "ok":
        log.info("source %s is back: it answers again", source)
    await store.save(after)


async def record_error(
    session: AsyncSession, source: str, error: str, now: datetime | None = None
) -> None:
    now = now or datetime.now(UTC)
    store = HealthStore(session)
    await store.save(on_error(await store.load(source, now), now, error))


async def evaluate_all(session: AsyncSession, now: datetime | None = None) -> list[Transition]:
    """Re-judge every registered source; return the status changes (already logged)."""
    now = now or datetime.now(UTC)
    store = HealthStore(session)
    changes: list[Transition] = []
    for name, rule in sorted(_RULES.items()):
        state, change = evaluate(await store.load(name, now), rule, now)
        await store.save(state)
        if change is not None:
            level = logging.WARNING if change.new != "ok" else logging.INFO
            log.log(level, "source %s: %s -> %s %s", name, change.old, change.new, change.reason)
            changes.append(change)
    return changes


async def current_statuses(session: AsyncSession) -> dict[str, Status]:
    rows = await session.execute(text("SELECT source, status FROM events.source_health"))
    return {source: status for source, status in rows}
