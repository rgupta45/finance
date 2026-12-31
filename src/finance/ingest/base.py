"""The shapes every source adapter shares (LLD 5.1, C1 section 5).

An adapter turns a source's payloads into `RawItem`s (fetch or stream) and then into
`NormalizedEvent`s (normalize, a pure function tested against recorded fixtures). The
pipeline does the rest: company matching, fingerprints, deduplication, storage.
"""

from collections.abc import AsyncIterator
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator


class EventKind(StrEnum):
    """Mirrors the events.kind enum in the database (migration 0004)."""

    NEWS = "news"
    FILING = "filing"
    HALT = "halt"
    SOCIAL = "social"
    PRICE_BAR = "price_bar"
    FUNDAMENTAL = "fundamental"
    MACRO = "macro"
    CORPORATE_ACTION = "corporate_action"
    PRESS_RELEASE = "press_release"
    EARNINGS = "earnings"


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware (UTC)")
    return value


class ExtractedNumber(BaseModel):
    """A figure found in the text, in a canonical form so "$2B" equals "$2,000 million".

    kind: money | percent | count | per_share. `value` is in base units (dollars, percent
    points, units). `text` is how it appeared, for display and debugging.
    """

    model_config = ConfigDict(frozen=True)

    kind: Literal["money", "percent", "count", "per_share"]
    value: float
    text: str

    def key(self) -> tuple[str, float]:
        """Identity used to compare facts across copies of a story (rounded to 4 sig. fig.)."""
        return (self.kind, float(f"{self.value:.4g}"))


class RawItem(BaseModel):
    """One payload as received, before any interpretation."""

    source: str
    source_item_id: str
    payload: dict[str, Any]
    received_at: datetime

    @field_validator("received_at")
    @classmethod
    def _check_received(cls, value: datetime) -> datetime | None:
        return _aware(value)


class NormalizedEvent(BaseModel):
    """The standard event shape (C1 section 5), before matching and deduplication."""

    source: str
    source_item_id: str
    kind: EventKind
    published_at: datetime | None
    received_at: datetime
    title: str | None = None
    body: str | None = None
    url: str | None = None
    numbers: list[ExtractedNumber] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)
    # Identifiers the payload states outright (e.g. Alpaca's symbols, a filing's CIK).
    # Matching trusts these first (LLD 5.1).
    tickers: list[str] = Field(default_factory=list)
    ciks: list[str] = Field(default_factory=list)
    raw: dict[str, Any]

    @field_validator("published_at", "received_at")
    @classmethod
    def _check_times(cls, value: datetime | None) -> datetime | None:
        return _aware(value)


class HeartbeatRule(BaseModel):
    """When a source counts as silent (LLD 7.2).

    max_silence_s: no item for longer than this, inside the active window, means silent.
    window: when silence counts. "regular" and "extended" follow the NYSE calendar;
    "weekdays" is Mon-Fri New York time whatever the calendar; "always" is 24/7.
    lag_alarm: whether a slow hour (median lag over 3x the usual) marks the source degraded.
    Off for sources whose lag is the provider's own publishing delay, not ours (D-145).
    """

    model_config = ConfigDict(frozen=True)

    max_silence_s: int = Field(gt=0)
    window: Literal["regular", "extended", "weekdays", "always"] = "regular"
    lag_alarm: bool = True


@runtime_checkable
class SourceAdapter(Protocol):
    """One per source. Stream adapters implement `stream`; poll and batch ones, `fetch`."""

    name: str
    mode: Literal["stream", "poll", "batch"]
    expected_heartbeat: HeartbeatRule

    def fetch(self, since: datetime | None) -> AsyncIterator[RawItem]: ...

    def stream(self) -> AsyncIterator[RawItem]: ...

    def normalize(self, item: RawItem) -> list[NormalizedEvent]: ...
