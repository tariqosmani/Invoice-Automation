"""Partial goods receipts and the current three-way result for an invoice."""

import uuid
from datetime import date, datetime

from sqlalchemy import JSON, Date, DateTime, ForeignKey, String, UniqueConstraint, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class GoodsReceipt(Base):
    __tablename__ = "goods_receipts"
    __table_args__ = (UniqueConstraint("po_id", "receipt_number", name="uq_goods_receipt_number"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    po_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("purchase_orders.id"), index=True)
    receipt_number: Mapped[str] = mapped_column(String(255))
    received_on: Mapped[date] = mapped_column(Date)
    lines: Mapped[list[dict]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ReceiptMatch(Base):
    __tablename__ = "receipt_matches"

    invoice_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("invoices.id", ondelete="CASCADE"), primary_key=True
    )
    po_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("purchase_orders.id"), index=True)
    status: Mapped[str] = mapped_column(String(24))
    receipts: Mapped[list[str]] = mapped_column(JSON)
    lines: Mapped[list[dict]] = mapped_column(JSON)
    issues: Mapped[list[dict]] = mapped_column(JSON)
