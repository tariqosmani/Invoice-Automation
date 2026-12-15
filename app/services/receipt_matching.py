"""Reconcile billed quantities against order lines and recorded deliveries."""

import json
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import settings
from app.models.goods_receipt import GoodsReceipt, ReceiptMatch
from app.models.invoice import ApprovalStatus, Invoice, InvoiceStatus
from app.models.purchase_order import POStatus, PurchaseOrder
from app.services.risk import normalise_vendor


def order_lines(po: PurchaseOrder) -> list[dict]:
    try:
        lines = json.loads(po.line_items) if isinstance(po.line_items, str) else po.line_items
    except ValueError:
        return []
    return (
        lines if isinstance(lines, list) and all(isinstance(line, dict) for line in lines) else []
    )


async def lock_order(db: AsyncSession, po_id: UUID) -> bool | None:
    # A write lock serializes receipt creation and capacity checks on both database backends.
    return await db.scalar(
        update(PurchaseOrder)
        .where(PurchaseOrder.id == po_id)
        .values(
            requires_receipt=PurchaseOrder.requires_receipt, updated_at=PurchaseOrder.updated_at
        )
        .returning(PurchaseOrder.requires_receipt)
        .execution_options(synchronize_session=False)
    )


def _number(value) -> Decimal | None:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _key(value) -> str:
    return " ".join(str(value or "").casefold().split())


def _line_number(line, po_lines: list[dict]) -> int | None:
    code = _key(line.item_code)
    description = _key(line.description)
    coded = [
        i
        for i, po_line in enumerate(po_lines, 1)
        if code and code == _key(po_line.get("item_code"))
    ]
    candidates = coded or [
        i
        for i, po_line in enumerate(po_lines, 1)
        if description
        and description == _key(po_line.get("description"))
        and not (code and _key(po_line.get("item_code")))
    ]
    return candidates[0] if len(candidates) == 1 else None


async def _prior_billing(
    db: AsyncSession, invoice: Invoice, po: PurchaseOrder, po_lines: list[dict]
):
    quantities = defaultdict(Decimal)
    reserved = await db.scalars(
        select(ReceiptMatch)
        .join(Invoice, Invoice.id == ReceiptMatch.invoice_id)
        .where(
            ReceiptMatch.po_id == po.id,
            ReceiptMatch.invoice_id != invoice.id,
            ReceiptMatch.status == "matched",
            Invoice.approval_status != ApprovalStatus.rejected,
        )
    )
    for result in reserved:
        for line in result.lines:
            quantities[line["po_line_number"]] += Decimal(line["invoice_quantity"])

    # Older bills already linked to this order still use up capacity when receipts are enabled.
    legacy = await db.scalars(
        select(Invoice)
        .options(selectinload(Invoice.line_items))
        .outerjoin(ReceiptMatch, ReceiptMatch.invoice_id == Invoice.id)
        .where(
            Invoice.matched_po_id == po.id,
            Invoice.id != invoice.id,
            Invoice.approval_status != ApprovalStatus.rejected,
            or_(Invoice.status == InvoiceStatus.done, Invoice.xero_invoice_id.is_not(None)),
            ReceiptMatch.invoice_id.is_(None),
        )
    )
    unresolved = []
    for previous in legacy:
        if not previous.line_items:
            unresolved.append(previous.original_filename)
            continue
        for line in previous.line_items:
            number = _line_number(line, po_lines)
            if number is None or line.quantity is None or line.quantity <= 0:
                unresolved.append(previous.original_filename)
                break
            quantities[number] += line.quantity
    return quantities, unresolved


async def reconcile_receipts(
    db: AsyncSession, invoice: Invoice, po: PurchaseOrder, prior: ReceiptMatch | None
) -> ReceiptMatch:
    """Update the invoice's reconciliation under the purchase order write lock."""
    issues = []

    def issue(code: str, reason: str) -> None:
        issues.append({"code": code, "reason": reason})

    data = invoice.extracted_data
    number = po.po_number
    if po.status == POStatus.cancelled:
        issue("po_cancelled", f"Purchase order {number} is cancelled.")
    reference = data.po_number or data.invoice_number
    if _key(reference) != _key(number):
        issue("po_reference", f"Confirm purchase order {number} in the invoice's PO number field.")
    if not data.vendor_name or normalise_vendor(data.vendor_name) != normalise_vendor(
        po.vendor_name
    ):
        issue("vendor_mismatch", f"Invoice supplier must match {po.vendor_name} on PO {number}.")
    if _key(data.currency) != _key(po.currency):
        issue("currency_mismatch", f"Invoice currency must match {po.currency} on PO {number}.")

    po_lines = order_lines(po)
    if not po_lines or not invoice.line_items:
        issue("missing_lines", "The invoice and purchase order both need itemized lines.")

    receipts = list(
        await db.scalars(
            select(GoodsReceipt)
            .where(GoodsReceipt.po_id == po.id)
            .order_by(GoodsReceipt.received_on, GoodsReceipt.receipt_number)
        )
    )
    received = defaultdict(Decimal)
    for receipt in receipts:
        for line in receipt.lines:
            received[line["po_line_number"]] += Decimal(line["quantity"])

    billed, unresolved = await _prior_billing(db, invoice, po, po_lines)
    if unresolved:
        issue(
            "prior_billing",
            "Could not reconcile earlier billing on this PO: " + ", ".join(sorted(set(unresolved))),
        )

    quantities = defaultdict(Decimal)
    qty_tolerance = settings.po_quantity_tolerance_pct / 100
    price_tolerance = settings.po_price_tolerance_pct / 100
    for line in invoice.line_items:
        label = f"Invoice line {line.line_number}"
        po_line_number = _line_number(line, po_lines)
        if po_line_number is None:
            issue(
                "item_mismatch",
                f"{label} ({line.description or line.item_code or 'unnamed item'}) "
                "has no unique PO line.",
            )
            continue
        po_line = po_lines[po_line_number - 1]
        if line.quantity is None or line.quantity <= 0:
            issue("invalid_quantity", f"{label} needs a positive billed quantity.")
            continue
        quantities[po_line_number] += line.quantity
        if line.unit and po_line.get("unit") and _key(line.unit) != _key(po_line["unit"]):
            issue(
                "unit_mismatch",
                f"{label} uses {line.unit}, but PO line {po_line_number} uses {po_line['unit']}.",
            )
        price = _number(po_line.get("unit_price"))
        if price is None or price < 0 or line.unit_price is None or line.unit_price < 0:
            issue("missing_price", f"{label} and PO line {po_line_number} need valid unit prices.")
        elif abs(line.unit_price - price) > price * price_tolerance:
            issue(
                "price_variance",
                f"{label} bills {line.unit_price:g} per unit. PO line {po_line_number} allows "
                f"{price:g} ± {settings.po_price_tolerance_pct:g}%.",
            )

    lines = []
    for index, quantity in sorted(quantities.items()):
        ordered = _number(po_lines[index - 1].get("quantity"))
        delivered = received[index]
        already_billed = billed[index]
        projected = quantity + already_billed
        if ordered is None or ordered <= 0:
            issue("invalid_quantity", f"PO line {index} needs a positive ordered quantity.")
        elif projected > ordered * (1 + qty_tolerance):
            issue(
                "ordered_quantity",
                f"PO line {index} has {ordered:g} ordered, {already_billed:g} already billed and "
                f"{quantity:g} on this invoice. This exceeds the "
                f"{settings.po_quantity_tolerance_pct:g}% quantity tolerance.",
            )
        if delivered == 0 or projected > delivered * (1 + qty_tolerance):
            issue(
                "receipt_quantity",
                f"PO line {index} has {delivered:g} received, {already_billed:g} already billed "
                f"and {quantity:g} on this invoice. More received quantity is needed.",
            )
        lines.append(
            {
                "po_line_number": index,
                "description": str(po_lines[index - 1].get("description") or ""),
                "ordered_quantity": str(ordered) if ordered is not None else None,
                "received_quantity": str(delivered),
                "previously_billed": str(already_billed),
                "invoice_quantity": str(quantity),
            }
        )

    result = prior or ReceiptMatch(invoice_id=invoice.id)
    result.po_id = po.id
    result.receipts = [receipt.receipt_number for receipt in receipts]
    result.lines = lines
    result.issues = issues
    if not issues:
        result.status = "matched"
    elif all(item["code"] == "receipt_quantity" for item in issues):
        result.status = "awaiting_receipt"
    else:
        result.status = "mismatch"
    db.add(result)
    await db.flush()
    return result
