"""Settings registry: types, scopes and resolution order (LLD 3.3)."""

from typing import Literal

import pytest

from finance.core.errors import InvalidSettingValueError, UnknownSettingError
from finance.core.settings import SettingDef, SettingsRegistry, resolve

CAP = SettingDef(
    key="risk.single_stock_cap",
    type_=float,
    default=0.15,
    scopes=frozenset({"installation", "user"}),
    description="Largest share of the portfolio in one stock (D-049).",
)


def test_resolution_order_company_user_installation_default() -> None:
    d = SettingDef("x.y", float, 1.0, frozenset({"installation", "user", "company"}), "")
    assert resolve(d, {}) == 1.0
    assert resolve(d, {"installation": 2}) == 2.0
    assert resolve(d, {"installation": 2, "user": 3}) == 3.0
    assert resolve(d, {"installation": 2, "user": 3, "company": 4}) == 4.0


def test_values_at_scopes_the_setting_does_not_allow_are_ignored() -> None:
    assert resolve(CAP, {"company": 0.5}) == 0.15


def test_values_are_validated_and_converted() -> None:
    assert CAP.validate("0.2") == 0.2
    with pytest.raises(InvalidSettingValueError):
        CAP.validate("lots")
    stages = SettingDef("risk.dip_stages", list[float], [-0.1, -0.2], frozenset({"user"}), "")
    assert stages.validate([-0.1, "-0.3"]) == [-0.1, -0.3]
    mode = SettingDef("vol.estimator", Literal["ewma", "garch"], "ewma", frozenset({"user"}), "")
    with pytest.raises(InvalidSettingValueError):
        mode.validate("magic")


def test_bad_default_is_rejected_at_definition() -> None:
    with pytest.raises(InvalidSettingValueError):
        SettingDef("a.b", int, "not a number", frozenset({"user"}), "")


def test_registry_rejects_conflicting_duplicates_and_unknown_keys() -> None:
    reg = SettingsRegistry()
    reg.register(CAP)
    reg.register(CAP)  # same definition again is fine (module re-import)
    with pytest.raises(ValueError, match="registered twice"):
        reg.register(SettingDef(CAP.key, float, 0.2, frozenset({"user"}), "different default"))
    with pytest.raises(UnknownSettingError):
        reg.get("nope")
    assert reg.keys() == ["risk.single_stock_cap"]
