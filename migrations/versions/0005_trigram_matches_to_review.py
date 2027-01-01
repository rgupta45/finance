"""Trigram company matches are never links: move the stored ones to review (D-148).

In the 1a.1e soak every trigram match that had been linked was wrong (a common word such
as "star" or "flex" scoring 1.0 against a one-word company name). The matcher now always
marks trigram matches `review`; this moves the ones stored before the change. Data only.

Revision ID: 0005
Revises: 0004
Create Date: 2027-01-01
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "UPDATE events.event_company SET status = 'review' "
        "WHERE method = 'trigram' AND status = 'linked'"
    )


def downgrade() -> None:
    # Which rows were linked before isn't kept; review is the safe state either way.
    pass
