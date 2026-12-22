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
