"""Approval workflow API routes — token-based approve/reject."""

from __future__ import annotations

import logging
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import get_api_key
from app.database import get_session
from app.models.goods_receipt import GoodsReceipt
from app.models.purchase_order import POStatus, PurchaseOrder
from app.schemas import BankDetails, BankDetailsRequest
from app.services.receipt_matching import lock_order, order_lines

logger = logging.getLogger(__name__)

# ─── Schemas ───────────────────────────────────────────────────────


class PurchaseOrderCreate(BaseModel):
    po_number: str
    vendor_name: str
    line_items: list[dict] = []
    total_amount: Optional[Decimal] = None
    currency: str = "USD"
    status: str = "open"
    requires_receipt: bool = False


class PurchaseOrderResponse(BaseModel):
    id: uuid.UUID
    po_number: str
    vendor_name: str
    line_items: Optional[Any] = None
    total_amount: Optional[Decimal] = None
    currency: str
    status: str
    requires_receipt: bool
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class GoodsReceiptLine(BaseModel):
    po_line_number: Annotated[int, Field(gt=0)]
    quantity: Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=4)]


class GoodsReceiptCreate(BaseModel):
    receipt_number: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)
    ]
    received_on: date
    lines: Annotated[list[GoodsReceiptLine], Field(min_length=1)]


class GoodsReceiptResponse(GoodsReceiptCreate):
    id: uuid.UUID
    po_id: uuid.UUID
    created_at: datetime

    model_config = {"from_attributes": True}


class VendorCreate(BaseModel):
    canonical_name: str
    aliases: list[str] = []
    tax_id: Optional[str] = None
    payment_terms: Optional[str] = None
    is_approved: bool = False


class VendorUpdate(BaseModel):
    canonical_name: Optional[str] = None
    aliases: Optional[list[str]] = None
    tax_id: Optional[str] = None
    payment_terms: Optional[str] = None
    is_approved: Optional[bool] = None


class VendorResponse(BaseModel):
    id: uuid.UUID
    canonical_name: str
    aliases: Optional[Any] = None
    tax_id: Optional[str] = None
    payment_terms: Optional[str] = None
    is_approved: bool
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


# ─── Routers ──────────────────────────────────────────────────────

approvals_router = APIRouter(
    prefix="/api/v1/approvals",
    tags=["Approvals"],
)


purchase_orders_router = APIRouter(
    prefix="/api/v1/purchase-orders",
    tags=["Purchase Orders"],
    dependencies=[Depends(get_api_key)],
)


vendors_router = APIRouter(
    prefix="/api/v1/vendors",
    tags=["Vendors"],
    dependencies=[Depends(get_api_key)],
)


# ==============================
# Approval Endpoints (no auth required — token IS the auth)
# ==============================


def _confirmation_page(action: str) -> HTMLResponse:
    return HTMLResponse(
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        f"<title>{action} invoice</title><main><h1>{action} invoice</h1>"
        f'<form method="post"><button type="submit">{action} invoice</button></form></main></html>',
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@approvals_router.get("/{token}/approve", response_class=HTMLResponse)
async def confirm_approval(token: str) -> HTMLResponse:
    return _confirmation_page("Approve")


@approvals_router.get("/{token}/reject", response_class=HTMLResponse)
async def confirm_rejection(token: str) -> HTMLResponse:
    return _confirmation_page("Reject")


async def _complete_approval(db: AsyncSession, token: str, action: str) -> str:
    from app.services.approval import redeem_approval_token, send_approval_webhook

    result = await redeem_approval_token(db, token, action)
    if not result["success"]:
        raise HTTPException(status_code=400, detail=result["error"])
    await db.commit()
    await send_approval_webhook(result["invoice_id"], action)
    return result["invoice_id"]


@approvals_router.post("/{token}/approve")
async def approve_invoice(
    token: str,
    db: AsyncSession = Depends(get_session),
) -> dict:
    """Approve an invoice via approval token."""
    return {
        "message": "Invoice approved successfully",
        "invoice_id": await _complete_approval(db, token, "approved"),
    }


@approvals_router.post("/{token}/reject")
async def reject_invoice(
    token: str,
    db: AsyncSession = Depends(get_session),
) -> dict:
    """Reject an invoice via approval token."""
    return {
        "message": "Invoice rejected",
        "invoice_id": await _complete_approval(db, token, "rejected"),
    }


# ==============================
# Purchase Order Endpoints
# ==============================


@purchase_orders_router.post("", response_model=PurchaseOrderResponse, status_code=201)
async def create_purchase_order(
    po_data: PurchaseOrderCreate,
    db: AsyncSession = Depends(get_session),
) -> PurchaseOrderResponse:
    """Create a new purchase order."""
    # Check for duplicate PO number
    existing = await db.execute(
        select(PurchaseOrder).where(PurchaseOrder.po_number == po_data.po_number)
    )
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail=f"PO {po_data.po_number} already exists")

    import json

    po = PurchaseOrder(
        po_number=po_data.po_number,
        vendor_name=po_data.vendor_name,
        line_items=json.dumps(po_data.line_items) if po_data.line_items else None,
        total_amount=po_data.total_amount,
        currency=po_data.currency,
        status=po_data.status if hasattr(POStatus, po_data.status.lower()) else POStatus.open,
        requires_receipt=po_data.requires_receipt,
    )
    db.add(po)
    await db.flush()
    await db.refresh(po)
    return PurchaseOrderResponse.model_validate(po)


@purchase_orders_router.get("", response_model=list[PurchaseOrderResponse])
async def list_purchase_orders(
    status: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_session),
) -> list[PurchaseOrderResponse]:
    """List all purchase orders."""
    query = select(PurchaseOrder)
    if status:
        query = query.where(PurchaseOrder.status == status)
    query = query.order_by(PurchaseOrder.created_at.desc())

    result = await db.execute(query)
    pos = result.scalars().all()
    return [PurchaseOrderResponse.model_validate(po) for po in pos]


@purchase_orders_router.get("/{po_id}", response_model=PurchaseOrderResponse)
async def get_purchase_order(
    po_id: uuid.UUID,
    db: AsyncSession = Depends(get_session),
) -> PurchaseOrderResponse:
    """Get a purchase order by ID."""
    result = await db.execute(select(PurchaseOrder).where(PurchaseOrder.id == po_id))
    po = result.scalar_one_or_none()
    if not po:
        raise HTTPException(status_code=404, detail="Purchase order not found")
    return PurchaseOrderResponse.model_validate(po)


@purchase_orders_router.post(
    "/{po_id}/receipts", response_model=GoodsReceiptResponse, status_code=201
)
async def record_goods_receipt(
    po_id: uuid.UUID, request: GoodsReceiptCreate, db: AsyncSession = Depends(get_session)
) -> GoodsReceipt:
    if await lock_order(db, po_id) is None:
        raise HTTPException(404, "Purchase order not found")
    po = await db.get(PurchaseOrder, po_id, populate_existing=True)
    lines = [
        {"po_line_number": line.po_line_number, "quantity": format(line.quantity.normalize(), "f")}
        for line in sorted(request.lines, key=lambda line: line.po_line_number)
    ]
    existing = await db.scalar(
        select(GoodsReceipt).where(
            GoodsReceipt.po_id == po_id, GoodsReceipt.receipt_number == request.receipt_number
        )
    )
    if existing:
        if existing.received_on != request.received_on or existing.lines != lines:
            raise HTTPException(409, "Receipt number is already recorded with different details")
        return existing
    if po.status == POStatus.cancelled:
        raise HTTPException(409, "Cannot receive goods on a cancelled purchase order")
    if request.received_on > date.today():
        raise HTTPException(422, "Receipt date cannot be in the future")
    numbers = {line.po_line_number for line in request.lines}
    if len(numbers) != len(lines):
        raise HTTPException(422, "Each purchase order line can appear once per receipt")
    if max(numbers) > len(order_lines(po)):
        raise HTTPException(422, "Receipt refers to a purchase order line that does not exist")
    po.requires_receipt = True
    receipt = GoodsReceipt(
        po_id=po_id,
        receipt_number=request.receipt_number,
        received_on=request.received_on,
        lines=lines,
    )
    db.add(receipt)
    await db.flush()
    return receipt


@purchase_orders_router.get("/{po_id}/receipts", response_model=list[GoodsReceiptResponse])
async def list_goods_receipts(
    po_id: uuid.UUID, db: AsyncSession = Depends(get_session)
) -> list[GoodsReceipt]:
    if await db.get(PurchaseOrder, po_id) is None:
        raise HTTPException(404, "Purchase order not found")
    return list(
        await db.scalars(
            select(GoodsReceipt)
            .where(GoodsReceipt.po_id == po_id)
            .order_by(GoodsReceipt.received_on, GoodsReceipt.receipt_number)
        )
    )


# ==============================
# Vendor Endpoints
# ==============================


@vendors_router.post("", response_model=VendorResponse, status_code=201)
async def create_vendor(
    vendor_data: VendorCreate,
    db: AsyncSession = Depends(get_session),
) -> VendorResponse:
    """Create a new vendor master record."""
    from app.models.vendor import Vendor

    # Check for duplicate
    existing = await db.execute(
        select(Vendor).where(Vendor.canonical_name == vendor_data.canonical_name)
    )
    if existing.scalar_one_or_none():
        raise HTTPException(
            status_code=409,
            detail=f"Vendor '{vendor_data.canonical_name}' already exists",
        )

    import json

    vendor = Vendor(
        canonical_name=vendor_data.canonical_name,
        aliases=json.dumps(vendor_data.aliases) if vendor_data.aliases else None,
        tax_id=vendor_data.tax_id,
        payment_terms=vendor_data.payment_terms,
        is_approved=vendor_data.is_approved,
    )
    db.add(vendor)
    await db.flush()
    await db.refresh(vendor)
    return VendorResponse.model_validate(vendor)


@vendors_router.get("", response_model=list[VendorResponse])
async def list_vendors(
    db: AsyncSession = Depends(get_session),
) -> list[VendorResponse]:
    """List all vendors."""
    from app.models.vendor import Vendor

    result = await db.execute(select(Vendor).order_by(Vendor.canonical_name.asc()))
    vendors = result.scalars().all()
    return [VendorResponse.model_validate(v) for v in vendors]


@vendors_router.get("/{vendor_id}", response_model=VendorResponse)
async def get_vendor(
    vendor_id: uuid.UUID,
    db: AsyncSession = Depends(get_session),
) -> VendorResponse:
    """Get a vendor by ID."""
    from app.models.vendor import Vendor

    result = await db.execute(select(Vendor).where(Vendor.id == vendor_id))
    vendor = result.scalar_one_or_none()
    if not vendor:
        raise HTTPException(status_code=404, detail="Vendor not found")
    return VendorResponse.model_validate(vendor)


@vendors_router.patch("/{vendor_id}", response_model=VendorResponse)
async def update_vendor(
    vendor_id: uuid.UUID,
    vendor_data: VendorUpdate,
    db: AsyncSession = Depends(get_session),
) -> VendorResponse:
    """Update a vendor record."""
    from app.models.vendor import Vendor

    result = await db.execute(select(Vendor).where(Vendor.id == vendor_id))
    vendor = result.scalar_one_or_none()
    if not vendor:
        raise HTTPException(status_code=404, detail="Vendor not found")

    import json

    update_data = vendor_data.model_dump(exclude_unset=True)
    if "aliases" in update_data and update_data["aliases"] is not None:
        update_data["aliases"] = json.dumps(update_data["aliases"])
    elif "aliases" in update_data and update_data["aliases"] is None:
        update_data["aliases"] = None

    for field, value in update_data.items():
        if value is not None:
            setattr(vendor, field, value)

    await db.flush()
    await db.refresh(vendor)
    return VendorResponse.model_validate(vendor)


@vendors_router.put("/{vendor_id}/bank-details", response_model=BankDetails)
async def set_vendor_bank_details(
    vendor_id: uuid.UUID,
    request: BankDetailsRequest,
    db: AsyncSession = Depends(get_session),
) -> BankDetails:
    """The only way to record or change a vendor's bank details."""
    from app.models.risk import VendorBankDetails
    from app.models.vendor import Vendor

    if await db.get(Vendor, vendor_id) is None:
        raise HTTPException(status_code=404, detail="Vendor not found")
    values = request.model_dump(exclude={"changed_by"})
    if not any(values.values()):
        raise HTTPException(status_code=422, detail="Give an IBAN, account number or SWIFT code")

    record = await db.get(VendorBankDetails, vendor_id)
    if record is None:
        record = VendorBankDetails(vendor_id=vendor_id)
        db.add(record)
    before = BankDetails.model_validate(record).model_dump()
    for field, value in values.items():
        setattr(record, field, value)
    record.updated_by = request.changed_by
    await db.flush()
    # ponytail: history lives in the server log; add a table if it must be queryable.
    logger.warning(
        "Bank details of vendor %s changed by %s: %s -> %s",
        vendor_id,
        request.changed_by,
        before,
        values,
    )
    return BankDetails.model_validate(record)
