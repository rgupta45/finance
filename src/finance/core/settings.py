"""Typed settings registry (LLD 3.3, D-045).

Components register their settings at import time with `register(SettingDef(...))`.
Values are stored in `ops.setting` as JSON; every change also appends a row to
`ops.setting_change` (who, old value, new value, when).

Resolution order for a read: company -> user -> installation -> default.
"""

import json
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import UUID

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from finance.core.errors import InvalidSettingValueError, SettingScopeError, UnknownSettingError

Scope = Literal["installation", "user", "company"]
_ORDER: tuple[Scope, ...] = ("company", "user", "installation")


@dataclass(frozen=True)
class SettingDef:
    """One setting: its key, type, default and the scopes it may be overridden at."""

    key: str  # e.g. "risk.single_stock_cap"
    type_: Any  # any type pydantic can validate: float, int, list[float], a Literal, ...
    default: Any
    scopes: frozenset[Scope]
    description: str
    _adapter: TypeAdapter[Any] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not self.scopes:
            raise ValueError(f"{self.key}: at least one scope is required")
        object.__setattr__(self, "_adapter", TypeAdapter(self.type_))
        object.__setattr__(self, "default", self.validate(self.default))

    def validate(self, value: Any) -> Any:
        """Return the value converted to the setting's type, or raise."""
        try:
            return self._adapter.validate_python(value)
        except ValidationError as exc:
            raise InvalidSettingValueError(f"{self.key}: {exc.errors()[0]['msg']}") from None

    def to_json(self, value: Any) -> str:
        return self._adapter.dump_json(value).decode()


class SettingsRegistry:
    """The set of known settings. The app uses the global REGISTRY; tests make their own."""

    def __init__(self) -> None:
        self._defs: dict[str, SettingDef] = {}

    def register(self, definition: SettingDef) -> SettingDef:
        existing = self._defs.get(definition.key)
        if existing is not None and existing != definition:
            raise ValueError(f"setting {definition.key!r} registered twice with different values")
        self._defs[definition.key] = definition
        return definition

    def get(self, key: str) -> SettingDef:
        try:
            return self._defs[key]
        except KeyError:
            raise UnknownSettingError(key) from None

    def keys(self) -> list[str]:
        return sorted(self._defs)


REGISTRY = SettingsRegistry()
register = REGISTRY.register


def resolve(definition: SettingDef, stored: dict[Scope, Any]) -> Any:
    """Pick the most specific stored value allowed for this setting, else the default."""
    for scope in _ORDER:
        if scope in definition.scopes and scope in stored:
            return definition.validate(stored[scope])
    return definition.default


async def get_setting(
    session: AsyncSession,
    key: str,
    *,
    user_id: UUID | None = None,
    company_id: UUID | None = None,
    registry: SettingsRegistry = REGISTRY,
) -> Any:
    """Read a setting inside a (scoped) session. Row-level security hides other users' rows."""
    definition = registry.get(key)
    rows = await session.execute(
        text(
            "SELECT scope, value FROM ops.setting WHERE key = :key AND ("
            " scope = 'installation'"
            " OR (scope = 'user' AND scope_id = :user_id)"
            " OR (scope = 'company' AND scope_id = :company_id))"
        ),
        {"key": key, "user_id": user_id, "company_id": company_id},
    )
    stored: dict[Scope, Any] = {row.scope: row.value for row in rows}
    return resolve(definition, stored)


async def set_setting(
    session: AsyncSession,
    key: str,
    value: Any,
    *,
    scope: Scope,
    actor_id: UUID | None,
    scope_id: UUID | None = None,
    registry: SettingsRegistry = REGISTRY,
) -> None:
    """Validate and store a value, and append the change to the history.

    Admin-only rules for installation settings are enforced by the API layer; the
    database only guarantees that user-scope rows belong to the session's user.
    """
    definition = registry.get(key)
    if scope not in definition.scopes:
        raise SettingScopeError(f"{key} can't be set at scope {scope!r}")
    if (scope == "installation") != (scope_id is None):
        raise SettingScopeError("installation scope takes no scope_id; other scopes need one")
    value_json = definition.to_json(definition.validate(value))
    params = {"scope": scope, "scope_id": scope_id, "key": key, "value": value_json}
    old = await session.execute(
        text(
            "SELECT value FROM ops.setting WHERE scope = :scope "
            "AND scope_id IS NOT DISTINCT FROM :scope_id AND key = :key FOR UPDATE"
        ),
        params,
    )
    old_row = old.first()
    await session.execute(
        text(
            "INSERT INTO ops.setting (scope, scope_id, key, value) "
            "VALUES (:scope, :scope_id, :key, CAST(:value AS jsonb)) "
            "ON CONFLICT ON CONSTRAINT uq_setting DO UPDATE SET value = EXCLUDED.value"
        ),
        params,
    )
    await session.execute(
        text(
            "INSERT INTO ops.setting_change"
            " (actor_id, scope, scope_id, key, old_value, new_value) VALUES"
            " (:actor_id, :scope, :scope_id, :key, CAST(:old AS jsonb), CAST(:value AS jsonb))"
        ),
        {
            **params,
            "actor_id": actor_id,
            "old": None if old_row is None else json.dumps(old_row.value),
        },
    )
