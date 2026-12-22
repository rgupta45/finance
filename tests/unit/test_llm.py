"""LLM gateway: PII guard (LLD test 19), anonymized context, budget metering. No network."""

from dataclasses import dataclass, field
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import anthropic
import httpx2
import pytest
from pydantic import BaseModel, ValidationError

from finance.core.budget import BudgetGuard, Reservation
from finance.core.errors import (
    BudgetExceededError,
    LLMError,
    LLMRefusedError,
    PIIBlockedError,
)
from finance.core.llm import (
    PRICES,
    AnonymizedContext,
    LLMGateway,
    PublicText,
    check_pii,
    pii_kinds,
)


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("my ssn is 123-45-6789", "ssn"),
        ("card 4111 1111 1111 1111", "card"),
        ("card 4111-1111-1111-1111", "card"),
        ("acct 000123456789", "long_number"),
        ("reach me at someone@example.com", "email"),
        ("call +1 (415) 555-0100", "phone"),
        ("key: api_key=FAKE0000EXAMPLE", "secret_assignment"),  # gitleaks:allow - fake
    ],
)
def test_pii_guard_blocks_ssn_card_and_account_numbers(text: str, kind: str) -> None:
    assert kind in pii_kinds(text)
    with pytest.raises(PIIBlockedError) as info:
        check_pii(text)
    assert text not in str(info.value)  # the error names kinds, never the matched text


def test_luhn_separates_cards_from_other_long_numbers() -> None:
    assert "card" in pii_kinds("4111111111111111")
    assert "card" not in pii_kinds("4111111111111112")  # fails Luhn: still blocked as number
    assert "long_number" in pii_kinds("4111111111111112")


def test_ordinary_market_text_passes() -> None:
    check_pii("NVDA fell 4.2% after guidance cut; revenue $35.1B vs $36.0B consensus.")


def test_public_text_masks_contact_details() -> None:
    t = PublicText("Acme beats. Media contact: pr@acme.com, +1 415 555 0100.")
    assert "pr@acme.com" not in t
    assert "555 0100" not in t
    assert t.startswith("Acme beats.")


def test_anonymized_context_accepts_relative_figures() -> None:
    ctx = AnonymizedContext(
        tickers=("NVDA", "BRK.B"),
        numbers={"weight_pct": 4.2, "gain_pct": -12.5, "holding_days": 400},
        flags={"taxable": True},
        labels={"risk_level": "moderate", "account_type": "taxable"},
        notes={"thesis": "AI datacenter demand keeps growing for 3 more years."},
    )
    assert '"weight_pct": 4.2' in ctx.to_prompt()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"numbers": {"position_value": 15234.5}},
        {"numbers": {"cost_basis": 100.0}},
        {"numbers": {"cash": 2000.0}},
        {"labels": {"account_id": "x123"}},
        {"labels": {"broker": "Charles Schwab"}},  # not an enum-like token
        {"notes": {"thesis": "bought $5,000 more"}},
        {"notes": {"thesis": "about 2000 dollars"}},
        {"notes": {"thesis": "put in USD 5,000 after bonus"}},
        {"notes": {"thesis": "Rs. 40,000 more"}},
        {"notes": {"thesis": "added 4 lakh in March"}},
        {"notes": {"thesis": "ask jane@example.com"}},
        {"notes": {"thesis": "acct 000123456789"}},
        {"tickers": ("not a ticker",)},
        {"numbers": {"BadKey": 1.0}},
    ],
)
def test_anonymized_context_rejects_money_and_personal_data(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        AnonymizedContext(**kwargs)


# ---------------------------------------------------------------- gateway with fakes


class Verdict(BaseModel):
    severity: int


@dataclass
class FakeMessages:
    response: Any = None
    error: Exception | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)

    async def parse(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.response


@dataclass
class FakeClient:
    messages: FakeMessages


class MemoryBudget(BudgetGuard):
    """BudgetGuard with in-memory storage; the real charge() logic is exercised."""

    def __init__(self, cap: Decimal = Decimal("1")) -> None:
        super().__init__()
        self.cap = cap
        self.open: dict[int, Decimal] = {}
        self.settled: dict[int, Decimal] = {}
        self.released: list[int] = []
        self.estimates: dict[int, Decimal] = {}

    async def reserve(self, service: str, user_id: UUID | None, est_usd: Decimal) -> Reservation:
        spent = sum(self.open.values()) + sum(self.settled.values())
        if spent + est_usd > self.cap:
            raise BudgetExceededError("total", self.cap, spent + est_usd)
        rid = len(self.open) + len(self.settled) + len(self.released) + 1
        self.open[rid] = est_usd
        self.estimates[rid] = est_usd
        from datetime import date

        return Reservation(rid, service, user_id, date(2026, 12, 1), est_usd)

    async def settle(
        self, r: Reservation, actual_usd: Decimal, units: dict[str, Any] | None = None
    ) -> None:
        self.open.pop(r.id)
        self.settled[r.id] = actual_usd

    async def release(self, r: Reservation) -> None:
        self.open.pop(r.id)
        self.released.append(r.id)


def _response(stop: str = "end_turn", parsed: Any = None) -> Any:
    usage = SimpleNamespace(
        input_tokens=1000,
        output_tokens=200,
        cache_read_input_tokens=0,
        cache_creation_input_tokens=0,
    )
    return SimpleNamespace(stop_reason=stop, parsed_output=parsed, usage=usage)


async def _call(gw: LLMGateway, text: str = "Acme cuts guidance.", **kw: Any) -> Any:
    return await gw.structured(
        task="classify_news",
        model="claude-haiku-5-5",
        instructions="Rate severity 1-5.",
        output=Verdict,
        text=PublicText(text),
        effort="low",
        **kw,
    )


async def test_successful_call_is_metered_at_actual_cost() -> None:
    budget = MemoryBudget()
    msgs = FakeMessages(response=_response(parsed=Verdict(severity=4)))
    gw = LLMGateway(budget, FakeClient(msgs), prices=PRICES.default)
    result = await _call(gw, user_id=uuid4())
    assert result.output.severity == 4
    # 1000 in * 0.10/M + 200 out * 0.50/M
    assert result.cost_usd == Decimal("0.0002")
    assert list(budget.settled.values()) == [Decimal("0.0002")]
    sent = msgs.calls[0]
    assert sent["model"] == "claude-haiku-5-5"
    assert sent["output_format"] is Verdict
    assert sent["output_config"] == {"effort": "low"}
    assert "<public_text>" in sent["messages"][0]["content"]


async def test_pii_is_blocked_before_any_reservation_or_send() -> None:
    budget = MemoryBudget()
    msgs = FakeMessages(response=_response(parsed=Verdict(severity=1)))
    gw = LLMGateway(budget, FakeClient(msgs), prices=PRICES.default)
    with pytest.raises(PIIBlockedError):
        await gw.structured(
            task="t",
            model="claude-haiku-5-5",
            instructions="SSN 123-45-6789",
            output=Verdict,
            text=PublicText("hello"),
        )
    assert msgs.calls == [] and budget.open == {} and budget.settled == {}


async def test_plain_str_is_rejected_where_public_text_is_required() -> None:
    gw = LLMGateway(MemoryBudget(), FakeClient(FakeMessages()), prices=PRICES.default)
    with pytest.raises(TypeError):
        await gw.structured(
            task="t",
            model="claude-haiku-5-5",
            instructions="x",
            output=Verdict,
            text="raw user text",  # type: ignore[arg-type]
        )


async def test_budget_exceeded_means_nothing_is_sent() -> None:
    msgs = FakeMessages(response=_response(parsed=Verdict(severity=1)))
    gw = LLMGateway(MemoryBudget(cap=Decimal("0")), FakeClient(msgs), prices=PRICES.default)
    with pytest.raises(BudgetExceededError):
        await _call(gw)
    assert msgs.calls == []


async def test_api_error_status_releases_the_reservation() -> None:
    """The API answered with an error (e.g. 529 overloaded): nothing was billed."""
    response = httpx2.Response(529, request=httpx2.Request("POST", "https://api.invalid/v1"))
    error = anthropic.APIStatusError("overloaded", response=response, body=None)
    budget = MemoryBudget()
    gw = LLMGateway(budget, FakeClient(FakeMessages(error=error)), prices=PRICES.default)
    with pytest.raises(LLMError, match="HTTP 529"):
        await _call(gw)
    assert budget.released == [1] and budget.settled == {}


async def test_timeout_is_counted_at_the_estimate() -> None:
    """A timeout may come after the server did (and billed) the work: over-count, not under."""
    budget = MemoryBudget()
    gw = LLMGateway(
        budget, FakeClient(FakeMessages(error=TimeoutError("slow"))), prices=PRICES.default
    )
    with pytest.raises(LLMError):
        await _call(gw)
    assert budget.released == []
    (charged,) = budget.settled.values()
    assert charged == budget.estimates[1] > 0


async def test_unrounded_percentages_are_not_mistaken_for_account_numbers() -> None:
    ctx = AnonymizedContext(numbers={"weight_pct": 100 * 317 / 4523})
    assert ctx.numbers["weight_pct"] == 7.0086
    msgs = FakeMessages(response=_response(parsed=Verdict(severity=2)))
    gw = LLMGateway(MemoryBudget(), FakeClient(msgs), prices=PRICES.default)
    await gw.structured(
        task="explain",
        model="claude-haiku-5-5",
        instructions="Explain.",
        output=Verdict,
        context=ctx,
    )
    assert len(msgs.calls) == 1


async def test_masked_public_text_is_not_blocked_again() -> None:
    msgs = FakeMessages(response=_response(parsed=Verdict(severity=2)))
    gw = LLMGateway(MemoryBudget(), FakeClient(msgs), prices=PRICES.default)
    await _call(gw, text="Token: SOL rallies 12% after ETF approval.")
    assert "[REDACTED]" in msgs.calls[0]["messages"][0]["content"]


async def test_refusal_is_charged_and_raised() -> None:
    budget = MemoryBudget()
    gw = LLMGateway(
        budget, FakeClient(FakeMessages(response=_response(stop="refusal"))), prices=PRICES.default
    )
    with pytest.raises(LLMRefusedError):
        await _call(gw)
    assert list(budget.settled.values()) == [Decimal("0.0002")]


async def test_unknown_model_has_no_price() -> None:
    gw = LLMGateway(MemoryBudget(), FakeClient(FakeMessages()), prices=PRICES.default)
    with pytest.raises(LLMError, match="no price"):
        gw.estimate_usd("claude-unknown", 100, 100)


def test_estimate_is_an_upper_bound_on_cost() -> None:
    gw = LLMGateway(MemoryBudget(), FakeClient(FakeMessages()), prices=PRICES.default)
    est = gw.estimate_usd("claude-opus-5-5", prompt_chars=3000, max_tokens=500)
    usage = SimpleNamespace(input_tokens=800, output_tokens=500)
    assert est >= gw.cost_usd("claude-opus-5-5", usage)
