"""Store confirmed ledger codes on invoice lines."""

import sqlalchemy as sa
from alembic import op

revision = "009"
down_revision = "008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("line_items", sa.Column("account_code", sa.String(50), nullable=True))


def downgrade() -> None:
    op.drop_column("line_items", "account_code")
