"""Users, sharing, audit log and settings, with row-level security (LLD 4.7, 4.8).

Revision ID: 0001
Revises:
Create Date: 2026-12-22
"""

from collections.abc import Sequence

from alembic import op

from finance.store.rls import CURRENT_USER_ID, enable_rls_sql, private_table_sql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ME = CURRENT_USER_ID
# The actor on a history row is the session's user, or NULL only for a system worker.
_ACTOR_IS_ME = (
    f"(actor_id = {ME} OR (actor_id IS NULL AND current_setting('app.mode', true) = 'system'))"
)


def _run(statements: list[str]) -> None:
    for sql in statements:
        op.execute(sql)


def upgrade() -> None:
    _run(
        [
            "CREATE SCHEMA IF NOT EXISTS auth",
            "CREATE SCHEMA IF NOT EXISTS ops",
            "GRANT USAGE ON SCHEMA auth, ops TO app_rw",
            # ---- users (D-079). Display name, email and phone are encrypted (0.2b);
            # the *_bidx columns are blind indexes for lookups without decrypting.
            """
            CREATE TABLE auth.app_user (
              user_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
              role TEXT NOT NULL CHECK (role IN ('admin', 'member')),
              enc_display_name BYTEA NOT NULL,
              email_bidx BYTEA UNIQUE, enc_email BYTEA,
              phone_bidx BYTEA UNIQUE, enc_phone BYTEA,
              household_id UUID,
              status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
              created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """,
            # ---- read-only sharing grants (D-080)
            """
            CREATE TABLE auth.share_grant (
              owner_id UUID NOT NULL REFERENCES auth.app_user (user_id),
              viewer_id UUID NOT NULL REFERENCES auth.app_user (user_id),
              scope TEXT NOT NULL CHECK (scope IN ('portfolio_read', 'alerts_read', 'spend_read')),
              created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
              revoked_at TIMESTAMPTZ,
              PRIMARY KEY (owner_id, viewer_id, scope),
              CHECK (owner_id <> viewer_id)
            )
            """,
            # ---- audit log: add-only
            """
            CREATE TABLE auth.audit_log (
              id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
              at TIMESTAMPTZ NOT NULL DEFAULT now(),
              actor_id UUID, subject_user_id UUID,
              action TEXT NOT NULL,
              detail JSONB NOT NULL DEFAULT '{}'
            )
            """,
            # ---- settings registry storage (LLD 3.3). The LLD's primary key included the
            # nullable scope_id; a unique constraint with NULLS NOT DISTINCT does the same job.
            """
            CREATE TABLE ops.setting (
              id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
              scope TEXT NOT NULL CHECK (scope IN ('installation', 'user', 'company')),
              scope_id UUID,
              key TEXT NOT NULL,
              value JSONB NOT NULL,
              CHECK ((scope = 'installation') = (scope_id IS NULL)),
              CONSTRAINT uq_setting UNIQUE NULLS NOT DISTINCT (scope, scope_id, key)
            )
            """,
            """
            CREATE TABLE ops.setting_change (
              id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
              at TIMESTAMPTZ NOT NULL DEFAULT now(),
              actor_id UUID,
              scope TEXT NOT NULL, scope_id UUID, key TEXT NOT NULL,
              old_value JSONB, new_value JSONB
            )
            """,
        ]
    )

    # app_user: each user sees and edits only their own row. A new user is created in a
    # system-scoped transaction for the new id. Admin listing comes with C7, through a
    # narrow function that returns no financial data.
    _run(private_table_sql("auth.app_user"))
    # Users are disabled, not deleted. A user may edit only their own profile fields:
    # role, status and household are changed by admin functions (C7), so a member can
    # never promote themselves.
    _run(
        [
            "REVOKE UPDATE, DELETE ON auth.app_user FROM app_rw",
            "GRANT UPDATE (enc_display_name, email_bidx, enc_email, phone_bidx, enc_phone) "
            "ON auth.app_user TO app_rw",
        ]
    )

    # share_grant: owner and viewer can both see a grant; only the owner creates or
    # revokes it. Grants are never deleted (revoked_at is set instead).
    _run(enable_rls_sql("auth.share_grant"))
    _run(
        [
            f"CREATE POLICY involved_read ON auth.share_grant FOR SELECT "
            f"USING (owner_id = {ME} OR viewer_id = {ME})",
            f"CREATE POLICY owner_insert ON auth.share_grant FOR INSERT "
            f"WITH CHECK (owner_id = {ME})",
            f"CREATE POLICY owner_update ON auth.share_grant FOR UPDATE "
            f"USING (owner_id = {ME}) WITH CHECK (owner_id = {ME})",
            "GRANT SELECT, INSERT ON auth.share_grant TO app_rw",
            "GRANT UPDATE (revoked_at) ON auth.share_grant TO app_rw",
        ]
    )

    # audit_log: add-only. A user sees entries about them or made by them.
    # The recorded actor must be the session's own user, so nobody can write an entry
    # that blames someone else. The one exception: a worker in `system` mode acting for
    # a user records actor NULL ("the system") about that user.
    _run(enable_rls_sql("auth.audit_log"))
    _run(
        [
            f"CREATE POLICY involved_read ON auth.audit_log FOR SELECT "
            f"USING (subject_user_id = {ME} OR actor_id = {ME})",
            f"CREATE POLICY actor_insert ON auth.audit_log FOR INSERT "
            f"WITH CHECK ({_ACTOR_IS_ME} AND (actor_id IS NOT NULL OR subject_user_id = {ME}))",
            "GRANT SELECT, INSERT ON auth.audit_log TO app_rw",
        ]
    )

    # settings: installation and company rows are shared; user rows are private.
    # Who may change installation settings (admin only) is checked in the app layer.
    for table in ("ops.setting", "ops.setting_change"):
        _run(enable_rls_sql(table))
        op.execute(
            f"CREATE POLICY visible ON {table} FOR SELECT "
            f"USING (scope <> 'user' OR scope_id = {ME})"
        )
        actor_rule = f" AND {_ACTOR_IS_ME}" if table == "ops.setting_change" else ""
        op.execute(
            f"CREATE POLICY writable ON {table} FOR INSERT "
            f"WITH CHECK ((scope <> 'user' OR scope_id = {ME}){actor_rule})"
        )
    _run(
        [
            f"CREATE POLICY writable_update ON ops.setting FOR UPDATE "
            f"USING (scope <> 'user' OR scope_id = {ME}) "
            f"WITH CHECK (scope <> 'user' OR scope_id = {ME})",
            f"CREATE POLICY writable_delete ON ops.setting FOR DELETE "
            f"USING (scope <> 'user' OR scope_id = {ME})",
            "GRANT SELECT, INSERT, UPDATE, DELETE ON ops.setting TO app_rw",
            "GRANT SELECT, INSERT ON ops.setting_change TO app_rw",  # add-only history
        ]
    )


def downgrade() -> None:
    _run(
        [
            "DROP TABLE IF EXISTS ops.setting_change",
            "DROP TABLE IF EXISTS ops.setting",
            "DROP TABLE IF EXISTS auth.audit_log",
            "DROP TABLE IF EXISTS auth.share_grant",
            "DROP TABLE IF EXISTS auth.app_user",
            "DROP SCHEMA IF EXISTS auth",
        ]
    )
