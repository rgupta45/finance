"""Reset source lag baselines learned from restart re-reads (D-148).

Before D-148, the copies a feed re-delivered after a restart (hours old) counted toward its
median lag, and those windows were folded into the baseline: PR Newswire's went from about
3 minutes to 1.5 hours. Lag is now measured on new items only and one window can move the
baseline only so far, so each source relearns its baseline from its next clean window.
The current window restarts too, so lag it already counted can't become the new baseline.
Data only.

Revision ID: 0006
Revises: 0005
Create Date: 2027-01-01
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "UPDATE events.source_health SET lag_baseline_ms = NULL, p50_lag_ms = NULL, "
        "lag_samples_1h = 0, items_1h = 0, errors_1h = 0, window_start = now()"
    )


def downgrade() -> None:
    # The old baselines were wrong; nothing to restore.
    pass
