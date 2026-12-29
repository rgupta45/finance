"""Owner command line: `python -m finance.cli <command>` (1a.1b).

An entry point, like `jobs` and `api`: it may use any component. Commands that change a
user's data run in that user's row-level-security scope, so the CLI can't reach past it.
"""
