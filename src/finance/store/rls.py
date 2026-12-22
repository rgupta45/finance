"""SQL for the standard row-level security policy (LLD 4.8).

Migrations call `private_table_sql` for every private table, and the isolation tests use
the same function, so what is tested is exactly what is deployed.

`current_setting(..., true)` returns NULL when the setting was never defined in the
connection, but '' once a transaction-local value has been reset at commit. NULLIF turns
both into NULL, so an unscoped session matches no private rows instead of raising an error.
"""

import re
from typing import Literal, get_args

ShareScope = Literal["portfolio_read", "alerts_read", "spend_read"]

CURRENT_USER_ID = "NULLIF(current_setting('app.user_id', true), '')::uuid"
CURRENT_MODE = "current_setting('app.mode', true)"

_IDENT = re.compile(r"^[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*$")


def _check_table(table: str) -> str:
    """Accept only `schema.table` made of lower-case identifiers (no quoting games)."""
    if not _IDENT.match(table):
        raise ValueError(f"not a schema-qualified table name: {table!r}")
    return table


def enable_rls_sql(table: str) -> list[str]:
    """Turn RLS on and force it, so even the table owner is filtered."""
    t = _check_table(table)
    return [
        f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY",
        f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY",
    ]


def private_table_sql(
    table: str,
    *,
    user_column: str = "user_id",
    share_scope: ShareScope | None = None,
    add_only: bool = False,
) -> list[str]:
    """Statements that make `table` private to the user in `user_column`.

    - own_rows: a user reads and writes only rows carrying their own id.
    - shared_read (if share_scope is set): SELECT only, in shared_view mode, and only while
      the owner has an unrevoked grant of that scope to the viewer (D-080). Admins get no
      extra access: the database never looks at a user's role.
      Every private *data* table must go through this function: a viewer with any grant
      can load the owner's data key (crypto.user_key), so these per-table scope checks
      are what keep an `alerts_read` viewer out of ledger or spend rows.
    - add_only: app_rw may insert and read but never update or delete.
    """
    t = _check_table(table)
    if not re.match(r"^[a-z_][a-z0-9_]*$", user_column):
        raise ValueError(f"bad column name: {user_column!r}")
    if share_scope is not None and share_scope not in get_args(ShareScope):
        raise ValueError(f"unknown share scope: {share_scope!r}")
    stmts = enable_rls_sql(t)
    stmts.append(
        f"CREATE POLICY own_rows ON {t} "
        f"USING ({user_column} = {CURRENT_USER_ID}) "
        f"WITH CHECK ({user_column} = {CURRENT_USER_ID})"
    )
    if share_scope is not None:
        # Every interpolated value was checked above (identifier regex or fixed list).
        stmts.append(
            f"CREATE POLICY shared_read ON {t} FOR SELECT USING ("  # noqa: S608
            f"{CURRENT_MODE} = 'shared_view' AND EXISTS ("
            "SELECT 1 FROM auth.share_grant g "
            f"WHERE g.owner_id = {t}.{user_column} "
            f"AND g.viewer_id = {CURRENT_USER_ID} "
            f"AND g.scope = '{share_scope}' AND g.revoked_at IS NULL))"
        )
    privileges = "SELECT, INSERT" if add_only else "SELECT, INSERT, UPDATE, DELETE"
    stmts.append(f"GRANT {privileges} ON {t} TO app_rw")
    return stmts
