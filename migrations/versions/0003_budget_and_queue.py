"""Budget caps and ledger (LLD 3.5, 4.7) and the Procrastinate job queue schema (LLD 2.2).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-22
"""

from collections.abc import Sequence
from pathlib import Path

from alembic import op

from finance.store.rls import CURRENT_USER_ID, enable_rls_sql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ME = CURRENT_USER_ID
STALE_RESERVATION_MINUTES = 15
PROCRASTINATE_SQL = Path(__file__).resolve().parents[1] / "sql" / "procrastinate_3.12.0.sql"

# Who may see and write budget rows:
#   - a user's own rows (user_id = the session's user);
#   - shared rows (user_id IS NULL: installation-wide costs such as the server's X polling)
#     are visible to everyone, but only an unscoped system job may write them.
_VISIBLE = f"(user_id = {ME} OR user_id IS NULL)"
_WRITABLE = f"(user_id = {ME} OR (user_id IS NULL AND {ME} IS NULL))"


def _run(statements: list[str]) -> None:
    for sql in statements:
        op.execute(sql)


def upgrade() -> None:
    _run(
        [
            # ---- caps set by the admin. Defaults live in the settings registry; a row here
            # overrides them. service is a Service value, or 'total' for all services.
            # (The LLD's primary key included the nullable user_id; see migration 0001.)
            """
            CREATE TABLE ops.budget_cap (
              id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
              service TEXT NOT NULL,
              user_id UUID REFERENCES auth.app_user (user_id),
              monthly_usd NUMERIC(10, 2) NOT NULL CHECK (monthly_usd >= 0),
              CONSTRAINT uq_budget_cap UNIQUE NULLS NOT DISTINCT (service, user_id)
            )
            """,
            # ---- every paid call: reserved before, settled (actual cost) or released after.
            """
            CREATE TABLE ops.budget_ledger (
              id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
              at TIMESTAMPTZ NOT NULL DEFAULT now(),
              service TEXT NOT NULL,
              user_id UUID REFERENCES auth.app_user (user_id),
              month DATE NOT NULL CHECK (extract(day FROM month) = 1),
              est_usd NUMERIC(10, 4) NOT NULL CHECK (est_usd >= 0),
              usd NUMERIC(10, 4) NOT NULL CHECK (usd >= 0),
              units JSONB NOT NULL DEFAULT '{}',
              status TEXT NOT NULL CHECK (status IN ('reserved', 'settled', 'released')),
              settled_at TIMESTAMPTZ
            )
            """,
            "CREATE INDEX ix_budget_month ON ops.budget_ledger (month, service, user_id)",
        ]
    )

    # Caps: read-only for the app. A member can't raise their own cap.
    _run(enable_rls_sql("ops.budget_cap"))
    _run(
        [
            f"CREATE POLICY visible ON ops.budget_cap FOR SELECT USING {_VISIBLE}",
            "CREATE POLICY owner_manages ON ops.budget_cap TO app_migrate USING (true)",
            "GRANT SELECT ON ops.budget_cap TO app_rw",
        ]
    )

    # Ledger: own rows and shared rows; never deleted; only status, cost and units change.
    _run(enable_rls_sql("ops.budget_ledger"))
    _run(
        [
            f"CREATE POLICY visible ON ops.budget_ledger FOR SELECT USING {_VISIBLE}",
            f"CREATE POLICY writable ON ops.budget_ledger FOR INSERT WITH CHECK {_WRITABLE}",
            f"CREATE POLICY writable_update ON ops.budget_ledger FOR UPDATE "
            f"USING {_WRITABLE} WITH CHECK {_WRITABLE}",
            # Only the aggregate function below (running as app_migrate) reads every row.
            "CREATE POLICY aggregate_read ON ops.budget_ledger FOR SELECT TO app_migrate "
            "USING (true)",
            "GRANT SELECT, INSERT ON ops.budget_ledger TO app_rw",
            "GRANT UPDATE (usd, units, status, settled_at) ON ops.budget_ledger TO app_rw",
        ]
    )

    # A reservation still open after STALE_RESERVATION_MINUTES belongs to a call that
    # crashed or was killed: it stops counting, so one lost worker can't block a service
    # until the 1st. (A Claude call times out after 20 s x 3 attempts.)
    # The total and per-service caps cover everyone's spend, but RLS hides other users'
    # rows. This function returns sums only, never rows, and only the session's own user
    # sums, so a member learns the household total but not who spent what.
    _run(
        [
            f"""
            CREATE FUNCTION ops.budget_month_spend(p_month DATE, p_service TEXT)
            RETURNS TABLE (total_all NUMERIC, service_all NUMERIC,
                           user_total NUMERIC, user_service NUMERIC)
            LANGUAGE sql STABLE SECURITY DEFINER
            SET search_path = pg_catalog, pg_temp
            AS $$
              SELECT
                COALESCE(sum(l.usd), 0),
                COALESCE(sum(l.usd) FILTER (WHERE l.service = p_service), 0),
                COALESCE(sum(l.usd) FILTER (WHERE l.user_id = {ME}), 0),
                COALESCE(sum(l.usd) FILTER (WHERE l.service = p_service
                                              AND l.user_id = {ME}), 0)
              FROM ops.budget_ledger l
              WHERE l.month = p_month
                AND (l.status = 'settled'
                     OR (l.status = 'reserved'
                         AND l.at > now() - interval '{STALE_RESERVATION_MINUTES} minutes'))
            $$
            """,
            "REVOKE ALL ON FUNCTION ops.budget_month_spend(DATE, TEXT) FROM PUBLIC",
            "GRANT EXECUTE ON FUNCTION ops.budget_month_spend(DATE, TEXT) TO app_rw",
        ]
    )

    # ---- Procrastinate (MIT) job queue, in its own schema owned by app_migrate.
    # The worker and the app connect with search_path=procrastinate (core/queue.py).
    op.execute("CREATE SCHEMA procrastinate")
    op.execute("SET LOCAL search_path TO procrastinate, pg_catalog")
    # Run on the psycopg connection with no parameters, so the '%' characters in the
    # vendored SQL aren't read as placeholders. Same connection, same transaction.
    driver = op.get_bind().connection.driver_connection
    if driver is None:
        raise RuntimeError("no driver connection")
    driver.execute(PROCRASTINATE_SQL.read_text())
    op.execute("RESET search_path")
    _run(
        [
            "GRANT USAGE ON SCHEMA procrastinate TO app_rw",
            "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA procrastinate TO app_rw",
            "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA procrastinate TO app_rw",
            "GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA procrastinate TO app_rw",
        ]
    )


def downgrade() -> None:
    _run(
        [
            "DROP SCHEMA IF EXISTS procrastinate CASCADE",
            "DROP FUNCTION IF EXISTS ops.budget_month_spend(DATE, TEXT)",
            "DROP TABLE IF EXISTS ops.budget_ledger",
            "DROP TABLE IF EXISTS ops.budget_cap",
        ]
    )
