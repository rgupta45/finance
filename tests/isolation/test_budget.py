"""BudgetGuard against real Postgres: caps, 80% warnings, concurrency, privacy (LLD test 22)."""

import asyncio
import secrets
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine

from finance.core import budget as b
from finance.core.budget import BudgetGuard, Service
from finance.core.db import UserScope, scoped_session
from finance.core.errors import BudgetExceededError
from finance.core.llm import LLMGateway, PublicText
from finance.core.settings import Scope, SettingDef, SettingsRegistry
from tests.isolation.conftest import create_user

pytestmark = pytest.mark.integration

_INST: frozenset[Scope] = frozenset({"installation"})


def _registry(total: str = "10", per_user: str = "5", claude: str = "3") -> SettingsRegistry:
    reg = SettingsRegistry()
    reg.register(SettingDef(b.TOTAL_CAP.key, Decimal, Decimal(total), _INST, ""))
    reg.register(SettingDef(b.PER_USER_CAP.key, Decimal, Decimal(per_user), _INST, ""))
    reg.register(
        SettingDef(b.SERVICE_CAPS.key, dict[str, Decimal], {"claude": Decimal(claude)}, _INST, "")
    )
    reg.register(b.WARN_FRACTION)
    return reg


def _fresh_month() -> datetime:
    """A month no other test (or run) uses, so earlier spend doesn't leak in."""
    return datetime(2100 + secrets.randbelow(7000), 1 + secrets.randbelow(12), 15, tzinfo=UTC)


def _guard(rw: AsyncEngine, **caps: str) -> BudgetGuard:
    moment = _fresh_month()
    return BudgetGuard(rw, registry=_registry(**caps), now=lambda: moment)


async def test_budget_guard_blocks_at_cap_and_alerts_at_80pct(rw: AsyncEngine) -> None:
    user = await create_user(rw)
    guard = _guard(rw, claude="3")
    first = await guard.reserve(Service.CLAUDE, user, Decimal("2"))
    assert first.warnings == ()
    second = await guard.reserve(Service.CLAUDE, user, Decimal("0.5"))  # 2.5 >= 80% of 3
    assert [w.cap for w in second.warnings] == ["service:claude"]
    with pytest.raises(BudgetExceededError) as info:
        await guard.reserve(Service.CLAUDE, user, Decimal("1"))  # 3.5 > 3
    assert info.value.cap == "service:claude"
    # Releasing frees the reserved amount; settling records the actual cost.
    await guard.release(second)
    await guard.settle(first, Decimal("1.2"), {"input_tokens": 10})
    third = await guard.reserve(Service.CLAUDE, user, Decimal("1.7"))  # 1.2 + 1.7 = 2.9
    assert third.id > second.id


async def test_per_user_cap_applies_across_services(rw: AsyncEngine) -> None:
    user = await create_user(rw)
    guard = _guard(rw, per_user="1", claude="100")
    await guard.reserve(Service.CLAUDE, user, Decimal("0.6"))
    with pytest.raises(BudgetExceededError) as info:
        await guard.reserve(Service.WHATSAPP, user, Decimal("0.5"))
    assert info.value.cap == "user_total"


async def test_total_cap_counts_other_users_without_showing_their_rows(rw: AsyncEngine) -> None:
    a, c = await create_user(rw), await create_user(rw)
    guard = _guard(rw, total="1", per_user="10", claude="10")
    await guard.reserve(Service.CLAUDE, a, Decimal("0.8"))
    with pytest.raises(BudgetExceededError) as info:
        await guard.reserve(Service.CLAUDE, c, Decimal("0.3"))
    assert info.value.cap == "total"
    async with scoped_session(UserScope(c), rw) as s:
        seen = await s.execute(
            text("SELECT count(*) FROM ops.budget_ledger WHERE user_id = :a"), {"a": a}
        )
        assert seen.scalar() == 0


async def test_concurrent_reservations_never_exceed_the_cap(rw: AsyncEngine) -> None:
    user = await create_user(rw)
    guard = _guard(rw, total="100", per_user="100", claude="5")

    async def one() -> bool:
        try:
            await guard.reserve(Service.CLAUDE, user, Decimal("1"))
            return True
        except BudgetExceededError:
            return False

    results = await asyncio.gather(*(one() for _ in range(12)))
    assert sum(results) == 5


async def test_charge_settles_on_success_and_releases_on_error(rw: AsyncEngine) -> None:
    user = await create_user(rw)
    guard = _guard(rw)
    async with guard.charge(Service.CLAUDE, user, Decimal("0.5")) as c:
        c.set_actual(Decimal("0.1"), {"output_tokens": 5})
    with pytest.raises(RuntimeError):
        async with guard.charge(Service.CLAUDE, user, Decimal("0.5")):
            raise RuntimeError("api down")
    async with scoped_session(UserScope(user), rw) as s:
        rows = await s.execute(
            text("SELECT status, usd FROM ops.budget_ledger WHERE user_id = :u ORDER BY id"),
            {"u": user},
        )
        assert [tuple(r) for r in rows] == [
            ("settled", Decimal("0.1000")),
            ("released", Decimal("0.0000")),
        ]


async def test_members_cannot_raise_their_own_cap_or_forge_spend(rw: AsyncEngine) -> None:
    user, other = await create_user(rw), await create_user(rw)
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with scoped_session(UserScope(user), rw) as s:
            await s.execute(
                text(
                    "INSERT INTO ops.budget_cap (service, user_id, monthly_usd) "
                    "VALUES ('total', :u, 1000)"
                ),
                {"u": user},
            )
    for stmt in (
        "INSERT INTO ops.budget_ledger (service, user_id, month, est_usd, usd, status) "
        "VALUES ('claude', :o, '2100-01-01', 0, 0, 'settled')",
        # Shared (installation) rows are written only by unscoped system jobs.
        "INSERT INTO ops.budget_ledger (service, user_id, month, est_usd, usd, status) "
        "VALUES ('x', NULL, '2100-01-01', 0, 0, 'settled')",
    ):
        with pytest.raises(DBAPIError, match="row-level security"):
            async with scoped_session(UserScope(user), rw) as s:
                await s.execute(text(stmt), {"o": other})
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with scoped_session(UserScope(user), rw) as s:
            await s.execute(text("DELETE FROM ops.budget_ledger"))


async def test_shared_costs_are_metered_without_a_user(rw: AsyncEngine) -> None:
    guard = _guard(rw)
    r = await guard.reserve(Service.X, None, Decimal("0.2"))
    await guard.settle(r, Decimal("0.15"))


class Verdict(BaseModel):
    severity: int


async def test_gateway_records_actual_cost_in_the_ledger(rw: AsyncEngine) -> None:
    user = await create_user(rw)
    usage = SimpleNamespace(
        input_tokens=2000,
        output_tokens=100,
        cache_read_input_tokens=0,
        cache_creation_input_tokens=0,
    )

    class Messages:
        async def parse(self, **_: Any) -> Any:
            return SimpleNamespace(
                stop_reason="end_turn", parsed_output=Verdict(severity=3), usage=usage
            )

    gw = LLMGateway(_guard(rw), SimpleNamespace(messages=Messages()))
    out = await gw.structured(
        task="classify_news",
        model="claude-haiku-5-5",
        instructions="Rate 1-5.",
        output=Verdict,
        text=PublicText("Acme halts trading."),
        user_id=user,
    )
    assert out.output.severity == 3
    async with scoped_session(UserScope(user), rw) as s:
        row = (
            await s.execute(
                text(
                    "SELECT status, usd, units->>'task' FROM ops.budget_ledger WHERE user_id = :u"
                ),
                {"u": user},
            )
        ).one()
        assert tuple(row) == ("settled", Decimal("0.0003"), "classify_news")


async def test_stale_reservations_stop_counting(rw: AsyncEngine) -> None:
    """A reservation left open by a crashed call doesn't block the service all month."""
    user = await create_user(rw)
    guard = _guard(rw, claude="3")
    month = b.month_of(guard._now())
    async with scoped_session(UserScope(user), rw) as s:
        await s.execute(
            text(
                "INSERT INTO ops.budget_ledger (at, service, user_id, month, est_usd, usd, status) "
                "VALUES (now() - interval '1 hour', 'claude', :u, :m, 3, 3, 'reserved')"
            ),
            {"u": user, "m": month},
        )
    await guard.reserve(Service.CLAUDE, user, Decimal("2"))  # would fail if the stale 3 counted


async def test_gateway_uses_admin_set_prices(rw: AsyncEngine) -> None:
    from finance.core.llm import PRICES
    from finance.core.settings import set_setting

    user = await create_user(rw)
    usage = SimpleNamespace(
        input_tokens=1_000_000,
        output_tokens=0,
        cache_read_input_tokens=0,
        cache_creation_input_tokens=0,
    )

    class Messages:
        async def parse(self, **_: Any) -> Any:
            return SimpleNamespace(
                stop_reason="end_turn", parsed_output=Verdict(severity=1), usage=usage
            )

    custom = {
        **PRICES.default,
        "claude-haiku-5-5": {
            "input": Decimal("1"),
            "output": Decimal("1"),
            "cache_read": Decimal("0"),
            "cache_write": Decimal("0"),
        },
    }
    async with scoped_session(UserScope(user), rw) as s:
        await set_setting(s, PRICES.key, custom, scope="installation", actor_id=user)
    try:
        gw = LLMGateway(
            _guard(rw, claude="100", per_user="100", total="100"),
            SimpleNamespace(messages=Messages()),
        )
        out = await gw.structured(
            task="t",
            model="claude-haiku-5-5",
            instructions="Rate.",
            output=Verdict,
            text=PublicText("Acme."),
            user_id=user,
        )
        assert out.cost_usd == Decimal("1")  # 1M input tokens at the admin price of $1/M
    finally:
        async with scoped_session(UserScope(user), rw) as s:
            await s.execute(
                text("DELETE FROM ops.setting WHERE scope = 'installation' AND key = :k"),
                {"k": PRICES.key},
            )
