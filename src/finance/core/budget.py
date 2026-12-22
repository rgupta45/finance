"""BudgetGuard: the single checkpoint for every paid call (LLD 3.5, D-043, D-070, D-081).

Flow for one paid call:
    async with guard.charge(Service.CLAUDE, user_id, est_usd) as c:
        response = await call_the_api()
        c.set_actual(cost_from(response), units={...})

`reserve` checks every applicable monthly cap and records a reservation, all inside one
transaction holding a single advisory lock, so concurrent reservations are serialized and
can never jointly cross a cap. After the call, the reservation is settled with the actual
cost, or released if nothing was charged.

Caps checked for a call on service S by user U in the current month:
  - total:          everyone, every service   (setting budget.total_monthly_usd)
  - service:S       everyone, service S       (setting budget.service_monthly_usd[S])
  - user_total      U, every service          (setting budget.per_user_monthly_usd)
  - user_service:S  U, service S              (only if the admin set a cap row for it)
A row in ops.budget_cap for (service, user) overrides the matching setting.
"""

import json
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from finance.core.db import UserScope, scoped_session, shared_session
from finance.core.errors import BudgetExceededError
from finance.core.settings import REGISTRY, Scope, SettingDef, SettingsRegistry, get_setting

log = logging.getLogger(__name__)


class Service(StrEnum):
    """Paid services metered by the guard."""

    CLAUDE = "claude"
    WHATSAPP = "whatsapp"
    VOICE = "voice"
    X = "x"


TOTAL = "total"  # the ops.budget_cap service value meaning "all services"

# One advisory lock for all budget reservations: calls are a few per minute, so a global
# lock costs nothing and makes the cap check and the insert atomic.
_LOCK_KEY = 0x6275_6467_6574_0001

_INSTALLATION: frozenset[Scope] = frozenset({"installation"})
TOTAL_CAP = SettingDef(
    "budget.total_monthly_usd",
    Decimal,
    Decimal("64"),
    _INSTALLATION,
    "Overall monthly cap for all paid services and all users (D-070).",
)
PER_USER_CAP = SettingDef(
    "budget.per_user_monthly_usd",
    Decimal,
    Decimal("10"),
    _INSTALLATION,
    "Monthly cap per user across that user's paid usage (D-081).",
)
SERVICE_CAPS = SettingDef(
    "budget.service_monthly_usd",
    dict[str, Decimal],
    {"claude": Decimal("15"), "whatsapp": Decimal("5"), "x": Decimal("15")},
    _INSTALLATION,
    "Monthly cap per service for all users together (D-070).",
)
WARN_FRACTION = SettingDef(
    "budget.warn_fraction",
    Decimal,
    Decimal("0.8"),
    _INSTALLATION,
    "Share of a cap at which a warning is raised (D-043).",
)
for _definition in (TOTAL_CAP, PER_USER_CAP, SERVICE_CAPS, WARN_FRACTION):
    REGISTRY.register(_definition)


@dataclass(frozen=True)
class CapWarning:
    """Spend on a cap crossed the warning fraction with this reservation."""

    cap: str
    limit_usd: Decimal
    spent_usd: Decimal


@dataclass(frozen=True)
class Reservation:
    id: int
    service: str
    user_id: UUID | None
    month: date
    est_usd: Decimal
    warnings: tuple[CapWarning, ...] = ()


@dataclass
class Charge:
    """Handed to the caller inside `charge()`; record the actual cost once known."""

    reservation: Reservation
    actual_usd: Decimal | None = None
    units: dict[str, Any] = field(default_factory=dict)

    def set_actual(self, usd: Decimal, units: dict[str, Any] | None = None) -> None:
        self.actual_usd = usd
        self.units = units or {}


def month_of(moment: datetime) -> date:
    """First day of the UTC month containing `moment`."""
    utc = moment.astimezone(UTC)
    return date(utc.year, utc.month, 1)


class BudgetGuard:
    def __init__(
        self,
        engine: AsyncEngine | None = None,
        *,
        registry: SettingsRegistry = REGISTRY,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._engine = engine
        self._registry = registry
        self._now = now

    @property
    def engine(self) -> AsyncEngine | None:
        """The engine used for budget and settings reads (None = the process default)."""
        return self._engine

    @asynccontextmanager
    async def _session(self, user_id: UUID | None) -> AsyncIterator[AsyncSession]:
        # Per-user charges run as a system worker for that user; shared charges unscoped.
        if user_id is None:
            async with shared_session(self._engine) as s:
                yield s
        else:
            async with scoped_session(UserScope(user_id, "system"), self._engine) as s:
                yield s

    async def _setting(self, s: AsyncSession, definition: SettingDef) -> Any:
        return await get_setting(s, definition.key, registry=self._registry)

    async def _caps(
        self, s: AsyncSession, service: str, user_id: UUID | None
    ) -> list[tuple[str, Decimal, str]]:
        """(cap name, limit, which spend figure it applies to)."""
        rows = await s.execute(
            text(
                "SELECT service, user_id, monthly_usd FROM ops.budget_cap "
                "WHERE service IN (:service, :total) "
                "AND (user_id IS NULL OR user_id = :user_id)"
            ),
            {"service": service, "total": TOTAL, "user_id": user_id},
        )
        override = {(r.service, r.user_id): Decimal(r.monthly_usd) for r in rows}
        caps: list[tuple[str, Decimal, str]] = [
            ("total", override.get((TOTAL, None), await self._setting(s, TOTAL_CAP)), "total_all")
        ]
        service_cap = override.get(
            (service, None), (await self._setting(s, SERVICE_CAPS)).get(service)
        )
        if service_cap is not None:
            caps.append((f"service:{service}", service_cap, "service_all"))
        if user_id is not None:
            per_user = override.get((TOTAL, user_id), await self._setting(s, PER_USER_CAP))
            caps.append(("user_total", per_user, "user_total"))
            if (service, user_id) in override:
                caps.append(
                    (f"user_service:{service}", override[(service, user_id)], "user_service")
                )
        return caps

    async def reserve(self, service: str, user_id: UUID | None, est_usd: Decimal) -> Reservation:
        """Record a reservation, or raise BudgetExceededError if any cap would be crossed."""
        if est_usd < 0:
            raise ValueError("estimate must be >= 0")
        month = month_of(self._now())
        async with self._session(user_id) as s:
            await s.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK_KEY})
            spend = (
                (
                    await s.execute(
                        text("SELECT * FROM ops.budget_month_spend(:month, :service)"),
                        {"month": month, "service": service},
                    )
                )
                .one()
                ._mapping
            )
            warn_at = await self._setting(s, WARN_FRACTION)
            warnings: list[CapWarning] = []
            for name, limit, figure in await self._caps(s, service, user_id):
                spent = Decimal(spend[figure])
                if spent + est_usd > limit:
                    log.warning("budget cap reached: %s", name)
                    raise BudgetExceededError(name, limit, spent + est_usd)
                if spent < limit * warn_at <= spent + est_usd:
                    warnings.append(CapWarning(name, limit, spent + est_usd))
            row_id = (
                await s.execute(
                    text(
                        "INSERT INTO ops.budget_ledger "
                        "(service, user_id, month, est_usd, usd, status) "
                        "VALUES (:service, :user_id, :month, :est, :est, 'reserved') RETURNING id"
                    ),
                    {"service": service, "user_id": user_id, "month": month, "est": est_usd},
                )
            ).scalar_one()
        for w in warnings:
            # Alert routing (C6) will turn this into a System alert; for now it's logged.
            log.warning("budget at %s%% of cap %s", int(warn_at * 100), w.cap)
        return Reservation(row_id, service, user_id, month, est_usd, tuple(warnings))

    async def _finish(
        self, r: Reservation, status: str, usd: Decimal, units: dict[str, Any]
    ) -> None:
        async with self._session(r.user_id) as s:
            done = await s.execute(
                text(
                    "UPDATE ops.budget_ledger SET status = :status, usd = :usd, "
                    "units = CAST(:units AS jsonb), settled_at = now() "
                    "WHERE id = :id AND status = 'reserved' RETURNING id"
                ),
                {"status": status, "usd": usd, "units": _json(units), "id": r.id},
            )
            if done.first() is None:
                raise ValueError(f"reservation {r.id} is not open")

    async def settle(
        self, r: Reservation, actual_usd: Decimal, units: dict[str, Any] | None = None
    ) -> None:
        """Record the actual cost. It may exceed the estimate: the money is already spent."""
        if actual_usd > r.est_usd:
            log.info("actual cost above estimate for %s", r.service)
        await self._finish(r, "settled", actual_usd, units or {})

    async def release(self, r: Reservation) -> None:
        """The call failed and nothing was charged."""
        await self._finish(r, "released", Decimal(0), {})

    @asynccontextmanager
    async def charge(
        self, service: str, user_id: UUID | None, est_usd: Decimal
    ) -> AsyncIterator[Charge]:
        """Reserve, run the block, then settle or release.

        If the block raises after `set_actual` was called, the call was still paid for,
        so the reservation is settled rather than released.
        """
        c = Charge(await self.reserve(service, user_id, est_usd))
        try:
            yield c
        except BaseException:
            if c.actual_usd is None:
                await self.release(c.reservation)
            else:
                await self.settle(c.reservation, c.actual_usd, c.units)
            raise
        await self.settle(
            c.reservation, c.actual_usd if c.actual_usd is not None else est_usd, c.units
        )


def _json(units: dict[str, Any]) -> str:
    return json.dumps(units, default=str, sort_keys=True)
