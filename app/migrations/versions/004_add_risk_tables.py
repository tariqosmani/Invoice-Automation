"""Add risk flags and vendor bank details

Revision ID: 004
Revises: 003
Create Date: 2026-12-14
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "004"
down_revision: Union[str, None] = "003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _timestamp(name: str, nullable: bool = False) -> sa.Column:
    default = None if nullable else sa.func.now()
    return sa.Column(name, sa.DateTime(timezone=True), server_default=default, nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "risk_flags",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("invoice_id", sa.Uuid(), sa.ForeignKey("invoices.id"), nullable=False),
        sa.Column("code", sa.String(30), nullable=False),
        sa.Column("key", sa.String(255), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        _timestamp("created_at"),
        _timestamp("cleared_at", nullable=True),
        sa.Column("cleared_by", sa.String(100), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
    )
    op.create_index("ix_risk_flags_invoice_id", "risk_flags", ["invoice_id"])
    op.create_table(
        "vendor_bank_details",
        sa.Column("vendor_id", sa.Uuid(), sa.ForeignKey("vendors.id"), primary_key=True),
        sa.Column("iban", sa.String(50), nullable=True),
        sa.Column("account", sa.String(100), nullable=True),
        sa.Column("swift", sa.String(20), nullable=True),
        sa.Column("updated_by", sa.String(100), nullable=False),
        _timestamp("updated_at"),
    )


def downgrade() -> None:
    op.drop_table("vendor_bank_details")
    op.drop_index("ix_risk_flags_invoice_id", table_name="risk_flags")
    op.drop_table("risk_flags")
