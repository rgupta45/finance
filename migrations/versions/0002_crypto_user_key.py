"""Per-user data keys for envelope encryption (LLD 3.4, 4.7; D-072, D-080).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-22
"""

from collections.abc import Sequence

from alembic import op

from finance.store.rls import CURRENT_MODE, CURRENT_USER_ID, private_table_sql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ME = CURRENT_USER_ID


def upgrade() -> None:
    statements = [
        "CREATE SCHEMA IF NOT EXISTS crypto",
        "GRANT USAGE ON SCHEMA crypto TO app_rw",
        # wrapped_dek = nonce(12B) | AES-GCM(KEK) of the 32-byte DEK, with the user id and
        # key version as authenticated data. The KEK itself is never in the database.
        """
        CREATE TABLE crypto.user_key (
          user_id UUID NOT NULL REFERENCES auth.app_user (user_id),
          key_version SMALLINT NOT NULL CHECK (key_version > 0),
          wrapped_dek BYTEA NOT NULL,
          created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
          retired_at TIMESTAMPTZ,
          PRIMARY KEY (user_id, key_version)
        )
        """,
        *private_table_sql("crypto.user_key"),
        # Keys are never deleted or overwritten: losing one would make that user's data
        # unreadable. The app may only mark an old version retired after a rotation.
        "REVOKE UPDATE, DELETE ON crypto.user_key FROM app_rw",
        "GRANT UPDATE (retired_at) ON crypto.user_key TO app_rw",
        # Shared view (D-080): a viewer needs the owner's key to read what was shared.
        # Allowed only in shared_view mode, only while the owner has an unrevoked grant
        # to this viewer; the data tables themselves still limit rows to the granted scope.
        f"CREATE POLICY shared_read ON crypto.user_key FOR SELECT USING ("  # noqa: S608 - constants only
        f"{CURRENT_MODE} = 'shared_view' AND EXISTS ("
        "SELECT 1 FROM auth.share_grant g "
        f"WHERE g.owner_id = user_key.user_id AND g.viewer_id = {ME} "
        "AND g.revoked_at IS NULL))",
    ]
    for sql in statements:
        op.execute(sql)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS crypto.user_key")
    op.execute("DROP SCHEMA IF EXISTS crypto")
