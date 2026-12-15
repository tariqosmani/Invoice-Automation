"""Store proposed invoice corrections and human decisions.

Revision ID: 007
Revises: 006
"""

import sqlalchemy as sa
from alembic import op

revision = "007"
down_revision = "006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_reports", sa.Column("changes", sa.JSON(), nullable=True))
    op.add_column("agent_reports", sa.Column("decision", sa.String(10), nullable=True))


def downgrade() -> None:
    op.drop_column("agent_reports", "decision")
    op.drop_column("agent_reports", "changes")
