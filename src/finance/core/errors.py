"""Domain exception hierarchy (LLD 1). The API maps these to HTTP codes (LLD 8.3)."""


class FinanceError(Exception):
    """Base class for all expected, domain-level errors."""


class ConfigError(FinanceError):
    """The process is misconfigured and must not start."""


class SettingError(FinanceError):
    """Base class for settings registry errors."""


class UnknownSettingError(SettingError):
    """The key is not in the registry."""


class InvalidSettingValueError(SettingError):
    """The value does not match the setting's type."""


class SettingScopeError(SettingError):
    """The setting can't be set at that scope, or the caller may not write it."""


class DecryptError(FinanceError):
    """A value could not be decrypted. Deliberately carries no detail about why."""

    def __init__(self) -> None:
        super().__init__("decryption failed")


class BudgetExceededError(FinanceError):
    """A paid call would cross a monthly cap. Callers take their documented fallback."""

    def __init__(self, cap: str, limit_usd: object, would_be_usd: object) -> None:
        super().__init__(f"budget cap {cap!r} would be exceeded: {would_be_usd} > {limit_usd}")
        self.cap = cap
        self.limit_usd = limit_usd
        self.would_be_usd = would_be_usd


class PIIBlockedError(FinanceError):
    """An outgoing LLM prompt contained personal or secret data; the call was not sent."""

    def __init__(self, kinds: set[str]) -> None:
        # Only the kinds are kept: the matched text itself must never reach logs.
        super().__init__(f"prompt blocked, contains: {', '.join(sorted(kinds))}")
        self.kinds = frozenset(kinds)


class UnsafeContextError(FinanceError, ValueError):
    """An AnonymizedContext value looked like an amount, a name or personal data."""


class LLMError(FinanceError):
    """The LLM call failed or returned nothing usable; callers use their fallback."""


class LLMRefusedError(LLMError):
    """The model declined the request (stop_reason == "refusal")."""
