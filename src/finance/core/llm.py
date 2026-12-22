"""LLMGateway: the only way the app talks to Claude (LLD 3.6, D-046, D-114, D-115).

What can reach Claude:
  - `PublicText`: text from public sources (news, filings, press releases). Contact details
    in it (emails, phone numbers) are masked first: they're never needed for analysis.
  - `AnonymizedContext`: percentages, flags, enum labels, tickers and short owner-written
    notes. Its validators reject money amounts, value-like keys and personal data.
  - Fixed instructions written in code (the system prompt).
Everything is scanned once more by the PII guard just before sending; a match raises
`PIIBlockedError` and nothing is sent.

Every call goes through BudgetGuard: an estimate is reserved first, then the actual cost
(from the response's token usage) is settled. Logs record model, tokens and cost, never
the prompt.

Specific tasks (classify_news, write_explanation, parse_trade_text, extract_links) are
added with the components that own their output schemas (C3, C6, C10); they call
`structured()`.
"""

import json
import logging
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal, Protocol, cast
from uuid import UUID

import anthropic
from pydantic import BaseModel, ConfigDict, Field, field_validator

from finance.core.budget import BudgetGuard, Service
from finance.core.config import get_config
from finance.core.db import shared_session
from finance.core.errors import (
    LLMError,
    LLMRefusedError,
    PIIBlockedError,
    UnsafeContextError,
)
from finance.core.logging import find_sensitive, redact
from finance.core.settings import REGISTRY, Scope, SettingDef, get_setting

log = logging.getLogger(__name__)

Effort = Literal["low", "medium", "high", "xhigh", "max"]

_INSTALLATION: frozenset[Scope] = frozenset({"installation"})
MODEL_CLASSIFY = REGISTRY.register(
    SettingDef(
        "llm.model_classify",
        str,
        "claude-haiku-5-5",
        _INSTALLATION,
        "Model for news classification and extraction (D-114).",
    )
)
MODEL_SECOND_LOOK = REGISTRY.register(
    SettingDef(
        "llm.model_second_look",
        str,
        "claude-opus-5-5",
        _INSTALLATION,
        "Model for the severity 4-5 second look on held stocks (D-114).",
    )
)
PRICES = REGISTRY.register(
    SettingDef(
        "llm.prices_usd_per_mtok",
        dict[str, dict[str, Decimal]],
        {
            # Anthropic list prices per million tokens (checked 2026-11). Haiku 5.5 prices
            # double above 100K-token prompts; our prompts stay far below that.
            "claude-haiku-5-5": {
                "input": Decimal("0.10"),
                "output": Decimal("0.50"),
                "cache_read": Decimal("0.01"),
                "cache_write": Decimal("0.125"),
            },
            "claude-opus-5-5": {
                "input": Decimal("4"),
                "output": Decimal("20"),
                "cache_read": Decimal("0.20"),
                "cache_write": Decimal("5"),
            },
        },
        _INSTALLATION,
        "USD per million tokens, by model, used to meter calls through BudgetGuard.",
    )
)

# ---------------------------------------------------------------- PII guard


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


_CARD_CANDIDATE = re.compile(r"\b\d(?:[ -]?\d){12,18}\b")


def pii_kinds(text: str) -> set[str]:
    """Kinds of personal or secret data in `text`. Same patterns as log redaction, plus a
    Luhn check that labels card numbers as such."""
    kinds = find_sensitive(text)
    for m in _CARD_CANDIDATE.finditer(text):
        if _luhn_ok(re.sub(r"\D", "", m.group())):
            kinds.add("card")
    return kinds


def check_pii(text: str) -> None:
    """Raise PIIBlockedError if `text` contains anything that must not leave the server."""
    kinds = pii_kinds(text)
    if kinds:
        raise PIIBlockedError(kinds)


# ---------------------------------------------------------------- input types


class PublicText(str):
    """Text from a public source. Contact details are masked on construction.

    Built only by ingestion from public event fields (C1); never from user data.
    """

    __slots__ = ()

    def __new__(cls, text: str) -> "PublicText":
        return super().__new__(cls, redact(text))


_KEY = r"^[a-z][a-z0-9_]{0,47}$"
_TICKER = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
_LABEL = re.compile(r"^[a-z0-9][a-z0-9_\-]{0,39}$")
# Keys that would carry money or identity rather than ratios. (`account_type` is allowed,
# D-046; account ids and numbers are not.)
_FORBIDDEN_KEY = re.compile(
    r"(amount|usd|dollar|balance|cash|value|cost|basis|price|account_(?:id|no|num)|acct"
    r"|name|email|phone|address)"
)
_CURRENCY = re.compile(
    r"[$€£₹¥]\s?\d"  # $5,000
    r"|\b(?:usd|eur|inr|gbp|rs\.?)\s?\d"  # USD 5,000 / Rs. 40,000
    r"|\b\d[\d,.]*\s?(?:usd|dollars?|bucks|grand|eur|euros?|inr|rupees?|gbp|pounds?"
    r"|lakhs?|lacs?|crores?|cr)\b",  # 5000 dollars / 4 lakh
    re.IGNORECASE,
)


class AnonymizedContext(BaseModel):
    """Portfolio context for Claude, in relative terms only (D-046).

    Percentages and ratios go in `numbers` (e.g. weight_pct=4.2, gain_pct=-12.0),
    yes/no facts in `flags`, enum values in `labels`, and short owner-written text such
    as the buy reason in `notes`. Names can't be detected reliably in free text, so notes
    must come from fields the owner writes for this purpose.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    tickers: tuple[str, ...] = ()
    numbers: dict[str, float] = Field(default_factory=dict)
    flags: dict[str, bool] = Field(default_factory=dict)
    labels: dict[str, str] = Field(default_factory=dict)
    notes: dict[str, str] = Field(default_factory=dict)

    @field_validator("tickers")
    @classmethod
    def _tickers(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        for t in v:
            if not _TICKER.match(t):
                raise UnsafeContextError(f"not a ticker: {t[:12]!r}")
        return v

    @field_validator("numbers", "flags", "labels", "notes")
    @classmethod
    def _keys(cls, v: dict[str, Any]) -> dict[str, Any]:
        for key in v:
            if not re.match(_KEY, key):
                raise UnsafeContextError(f"bad key: {key[:20]!r}")
            if _FORBIDDEN_KEY.search(key):
                raise UnsafeContextError(f"key looks like money or identity: {key!r}")
        return v

    @field_validator("numbers")
    @classmethod
    def _round(cls, v: dict[str, float]) -> dict[str, float]:
        # Full float precision (7.008622595622374) would trip the long-number PII rule, and
        # Claude needs no more than 4 decimals of a percentage or ratio.
        return {key: round(float(n), 4) for key, n in v.items()}

    @field_validator("labels")
    @classmethod
    def _labels(cls, v: dict[str, str]) -> dict[str, str]:
        for key, label in v.items():
            if not _LABEL.match(label):
                raise UnsafeContextError(f"label {key!r} must be an enum-like token")
        return v

    @field_validator("notes")
    @classmethod
    def _notes(cls, v: dict[str, str]) -> dict[str, str]:
        for key, note in v.items():
            if len(note) > 2000:
                raise UnsafeContextError(f"note {key!r} too long")
            if _CURRENCY.search(note):
                raise UnsafeContextError(f"note {key!r} contains a money amount")
            if pii_kinds(note):
                raise UnsafeContextError(f"note {key!r} contains personal data")
        return v

    def to_prompt(self) -> str:
        return json.dumps(self.model_dump(), sort_keys=True, ensure_ascii=False)


# ---------------------------------------------------------------- gateway


class MessagesAPI(Protocol):
    async def parse(self, **kwargs: Any) -> Any: ...


class LLMClient(Protocol):
    """The slice of `anthropic.AsyncAnthropic` the gateway uses (fakes implement it in tests)."""

    @property
    def messages(self) -> MessagesAPI: ...


@dataclass(frozen=True)
class LLMResult[T: BaseModel]:
    output: T
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal


def default_client() -> LLMClient:
    """The real Anthropic client. Raises LLMError until ANTHROPIC_API_KEY is configured."""
    config = get_config()
    if config.anthropic_api_key is None:
        raise LLMError("ANTHROPIC_API_KEY is not configured")
    client = anthropic.AsyncAnthropic(
        api_key=config.anthropic_api_key.get_secret_value(),
        timeout=config.llm_timeout_s,
        max_retries=config.llm_max_retries,  # the SDK retries 429, 529, 5xx, timeouts
    )
    return cast(LLMClient, client)


_MTOK = Decimal(1_000_000)
_CHARS_PER_TOKEN_ESTIMATE = 3  # conservative: real English is closer to 4


class LLMGateway:
    def __init__(
        self,
        budget: BudgetGuard,
        client: LLMClient | None = None,
        *,
        prices: dict[str, dict[str, Decimal]] | None = None,
    ) -> None:
        self._budget = budget
        self._client = client
        self._fixed_prices = prices  # tests pin prices; otherwise read the setting per call

    def _client_or_default(self) -> LLMClient:
        if self._client is None:
            self._client = default_client()
        return self._client

    async def current_prices(self) -> dict[str, dict[str, Decimal]]:
        """Prices from the `llm.prices_usd_per_mtok` setting (admin-editable)."""
        if self._fixed_prices is not None:
            return self._fixed_prices
        async with shared_session(self._budget.engine) as s:
            prices: dict[str, dict[str, Decimal]] = await get_setting(s, PRICES.key)
            return prices

    def _price(
        self, model: str, prices: dict[str, dict[str, Decimal]] | None = None
    ) -> dict[str, Decimal]:
        table = prices if prices is not None else (self._fixed_prices or PRICES.default)
        try:
            return table[model]
        except KeyError:
            raise LLMError(f"no price configured for model {model!r}") from None

    def estimate_usd(
        self,
        model: str,
        prompt_chars: int,
        max_tokens: int,
        prices: dict[str, dict[str, Decimal]] | None = None,
    ) -> Decimal:
        """Upper-bound cost: every prompt char a third of a token, full max_tokens output."""
        p = self._price(model, prices)
        in_tokens = Decimal(prompt_chars // _CHARS_PER_TOKEN_ESTIMATE + 1)
        return (in_tokens * p["input"] + Decimal(max_tokens) * p["output"]) / _MTOK

    def cost_usd(
        self, model: str, usage: Any, prices: dict[str, dict[str, Decimal]] | None = None
    ) -> Decimal:
        p = self._price(model, prices)
        cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
        cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
        return (
            Decimal(usage.input_tokens) * p["input"]
            + Decimal(usage.output_tokens) * p["output"]
            + Decimal(cache_read) * p["cache_read"]
            + Decimal(cache_write) * p["cache_write"]
        ) / _MTOK

    async def structured[T: BaseModel](
        self,
        *,
        task: str,
        model: str,
        instructions: str,
        output: type[T],
        text: PublicText | None = None,
        context: AnonymizedContext | None = None,
        user_id: UUID | None = None,
        max_tokens: int = 1024,
        effort: Effort | None = None,
    ) -> LLMResult[T]:
        """One call returning a validated `output` model.

        Raises PIIBlockedError (never sent), BudgetExceededError (caller falls back),
        LLMRefusedError or LLMError.
        """
        if text is not None and not isinstance(text, PublicText):
            raise TypeError("text must be PublicText")
        parts: list[str] = []
        if text is not None:
            parts.append(f"<public_text>\n{text}\n</public_text>")
        if context is not None:
            parts.append(f"<context>\n{context.to_prompt()}\n</context>")
        if not parts:
            raise ValueError("nothing to send")
        content = "\n\n".join(parts)
        check_pii(instructions)
        check_pii(content)

        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "system": instructions,
            "messages": [{"role": "user", "content": content}],
            "output_format": output,
        }
        if effort is not None:
            kwargs["output_config"] = {"effort": effort}

        prices = await self.current_prices()
        est = self.estimate_usd(model, len(instructions) + len(content), max_tokens, prices)
        async with self._budget.charge(Service.CLAUDE, user_id, est) as charge:
            try:
                response = await self._client_or_default().messages.parse(**kwargs)
            except LLMError:
                raise
            except anthropic.APIStatusError as exc:
                # The API answered with an error status (4xx, 429, 5xx): nothing was billed,
                # so leaving the block releases the reservation.
                log.warning(
                    "llm call rejected: task=%s model=%s status=%s", task, model, exc.status_code
                )
                raise LLMError(f"{task}: HTTP {exc.status_code}") from None
            except Exception as exc:
                # A timeout, a dropped connection or an unparseable answer may come after the
                # server has already done (and billed) the work. Count the estimate, so the
                # caps over-count rather than under-count.
                charge.set_actual(est, {"model": model, "task": task, "billing": "estimated"})
                log.warning(
                    "llm call failed: task=%s model=%s error=%s", task, model, type(exc).__name__
                )
                raise LLMError(f"{task}: {type(exc).__name__}") from None
            usage = response.usage
            cost = self.cost_usd(model, usage, prices)
            charge.set_actual(
                cost,
                {
                    "model": model,
                    "task": task,
                    "input_tokens": usage.input_tokens,
                    "output_tokens": usage.output_tokens,
                },
            )
            log.info(
                "llm call: task=%s model=%s in=%s out=%s usd=%s",
                task,
                model,
                usage.input_tokens,
                usage.output_tokens,
                cost,
            )
            if response.stop_reason == "refusal":
                raise LLMRefusedError(task)
            parsed = getattr(response, "parsed_output", None)
            if parsed is None:
                raise LLMError(f"{task}: no structured output (stop={response.stop_reason})")
        return LLMResult(parsed, model, usage.input_tokens, usage.output_tokens, cost)
