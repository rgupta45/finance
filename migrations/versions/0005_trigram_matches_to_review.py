"""Trigram company matches are never links: move the stored ones to review (D-148).

In the 1a.1e soak every trigram match that had been linked was wrong (a common word such
as "star" or "flex" scoring 1.0 against a one-word company name). The matcher now always
marks trigram matches `review`; this moves the ones stored before the change, and gives each
story the company its first item is now linked to (or none), since a story's company came
from its first item's best link. Data only.

Stored event fingerprints include the company chosen at the time; they only serve to spot
exact copies within 48 hours, so they are left as they are.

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
    op.execute(
        """
        UPDATE events.event_cluster c SET company_id = (
          SELECT ec.company_id FROM events.event_company ec
          WHERE ec.event_id = c.first_event_id AND ec.status = 'linked'
          ORDER BY ec.confidence DESC, ec.company_id::text LIMIT 1)
        WHERE c.company_id IS NOT NULL AND NOT EXISTS (
          SELECT 1 FROM events.event_company ec
          WHERE ec.event_id = c.first_event_id AND ec.company_id = c.company_id
            AND ec.status = 'linked')
        """
    )


def downgrade() -> None:
    # Which rows were linked before isn't kept; review is the safe state either way.
    pass
