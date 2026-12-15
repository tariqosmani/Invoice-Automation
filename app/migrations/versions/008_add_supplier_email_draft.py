"""Store supplier email drafts on exception reports.

Revision ID: 008
Revises: 007
"""

import sqlalchemy as sa
from alembic import op

revision = "008"
down_revision = "007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_reports", sa.Column("supplier_email_draft", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("agent_reports", "supplier_email_draft")
