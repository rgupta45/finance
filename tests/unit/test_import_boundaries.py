"""Enforce the LLD dependency rule (LLD section 1).

core <- store <- (ingest, signals, risk, alerts, ...) <- (jobs, api).
quant depends only on core and may be used by signals, risk, regime and backtest.
Component packages never import each other's internals.
"""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "finance"

# package -> finance packages it may import (itself is always allowed)
ALLOWED: dict[str, set[str]] = {
    "core": set(),
    "quant": {"core"},
    "store": {"core"},
    "ingest": {"core", "store"},
    "signals": {"core", "store", "quant"},
    "risk": {"core", "store", "quant"},
    "alerts": {"core", "store"},
    "regime": {"core", "store", "quant"},
    "backtest": {"core", "store", "quant", "risk"},  # reuses risk rule code (LLD section 12)
    "graphintel": {"core", "store"},
    "spend": {"core", "store", "quant"},
    "loans": {"core", "store"},
}
# Entry points may use any component. api may also enqueue jobs; jobs never imports api.
_COMPONENTS = set(ALLOWED)
ALLOWED["jobs"] = set(_COMPONENTS)
ALLOWED["api"] = _COMPONENTS | {"jobs"}
ALLOWED["cli"] = _COMPONENTS | {"jobs"}  # owner command line, an entry point too


def _finance_imports(path: Path) -> set[str]:
    """Return the top-level finance sub-packages imported by a module."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names = [node.module]
        for name in names:
            parts = name.split(".")
            if parts[0] == "finance" and len(parts) > 1:
                found.add(parts[1])
    return found


def test_every_package_is_listed() -> None:
    packages = {p.name for p in SRC.iterdir() if (p / "__init__.py").exists()}
    assert packages <= ALLOWED.keys(), f"add rules for: {packages - ALLOWED.keys()}"


def test_imports_follow_the_dependency_rule() -> None:
    violations = []
    for package, allowed in ALLOWED.items():
        pkg_dir = SRC / package
        if not pkg_dir.exists():
            continue
        for module in pkg_dir.rglob("*.py"):
            for imported in _finance_imports(module) - allowed - {package}:
                if (SRC / imported).is_dir():  # ignore top-level modules like __version__
                    violations.append(f"{module.relative_to(SRC)} imports finance.{imported}")
    assert not violations, "\n".join(violations)
