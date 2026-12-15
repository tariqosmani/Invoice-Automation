"""Store goods receipts and the current three-way reconciliation."""

import sqlalchemy as sa
from alembic import op

revision = "010"
down_revision = "009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "purchase_orders",
        sa.Column("requires_receipt", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.create_table(
        "goods_receipts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("po_id", sa.Uuid(), sa.ForeignKey("purchase_orders.id"), nullable=False),
        sa.Column("receipt_number", sa.String(255), nullable=False),
        sa.Column("received_on", sa.Date(), nullable=False),
        sa.Column("lines", sa.JSON(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("po_id", "receipt_number", name="uq_goods_receipt_number"),
    )
    op.create_index("ix_goods_receipts_po_id", "goods_receipts", ["po_id"])
    op.create_table(
        "receipt_matches",
        sa.Column(
            "invoice_id",
            sa.Uuid(),
            sa.ForeignKey("invoices.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("po_id", sa.Uuid(), sa.ForeignKey("purchase_orders.id"), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("receipts", sa.JSON(), nullable=False),
        sa.Column("lines", sa.JSON(), nullable=False),
        sa.Column("issues", sa.JSON(), nullable=False),
    )
    op.create_index("ix_receipt_matches_po_id", "receipt_matches", ["po_id"])


def downgrade() -> None:
    op.drop_table("receipt_matches")
    op.drop_table("goods_receipts")
    op.drop_column("purchase_orders", "requires_receipt")
