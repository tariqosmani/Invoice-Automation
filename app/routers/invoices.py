"""Invoice management API routes."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from base64 import b64encode
from datetime import datetime
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import Response
from sqlalchemy import Integer, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import settings
from app.core.auth import get_api_key
from app.database import get_session
from app.models.agent_report import AgentReport
from app.models.approval_token import ApprovalToken
from app.models.extracted_data import ExtractedData
from app.models.extraction_confidence import ExtractionConfidence
from app.models.goods_receipt import ReceiptMatch
from app.models.invoice import ApprovalStatus, Invoice, InvoiceSource, InvoiceStatus
from app.models.line_item import LineItem
from app.models.processing_log import ProcessingLog
from app.models.purchase_order import PurchaseOrder
from app.models.risk import RiskFlag, VendorBankDetails
from app.schemas import (
    AgentCorrection,
    AgentFixDecision,
    AgentReportResponse,
    ClearFlagRequest,
    DashboardStats,
    ExtractedDataResponse,
    FieldCorrection,
    InvoiceListResponse,
    InvoiceResponse,
    LineAccountRequest,
    LineItemResponse,
    PaginatedResponse,
    ProcessingLogResponse,
    ReviewRequest,
    ReviewResponse,
    RiskFlagResponse,
    UploadResponse,
)
from app.services.account_coding import suggest_accounts
from app.services.agent import AgentError, investigate, load_invoice
from app.services.approval import send_approval_webhook
from app.services.dashboard import operations_stats, usage_totals
from app.services.ingestion import create_invoice_record
from app.services.po_matching import match_purchase_order
from app.services.preprocessor import convert_to_images
from app.services.risk import DUPLICATE_CODES, open_flags, run_risk_checks
from app.services.validator import validate_extraction
from app.services.vendor_matching import match_vendor
from app.workers.invoice_worker import dispatch_invoice

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/invoices",
    tags=["Invoices"],
    dependencies=[Depends(get_api_key)],
)


@router.post("/upload", response_model=UploadResponse, status_code=201)
async def upload_invoice(
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_session),
) -> UploadResponse:
    """Upload a single invoice for processing."""
    content = await file.read()
    invoice = await create_invoice_record(
        db=db,
        filename=file.filename or "unknown",
        content=content,
        source=InvoiceSource.upload,
    )

    await db.commit()
    result = await dispatch_invoice(str(invoice.id))

    return UploadResponse(
        id=invoice.id,
        filename=invoice.original_filename,
        status=result["status"] if result is not None else invoice.status.value,
        message="Invoice processed."
        if result is not None
        else "Invoice uploaded and queued for processing.",
    )


@router.post("/upload/batch", response_model=list[UploadResponse], status_code=201)
async def upload_invoices_batch(
    files: list[UploadFile] = File(...),
    db: AsyncSession = Depends(get_session),
) -> list[UploadResponse]:
    """Upload multiple invoices at once."""
    responses = []
    for file in files:
        content = await file.read()
        invoice = await create_invoice_record(
            db=db,
            filename=file.filename or "unknown",
            content=content,
            source=InvoiceSource.upload,
        )
        await db.commit()
        result = await dispatch_invoice(str(invoice.id))
        responses.append(
            UploadResponse(
                id=invoice.id,
                filename=invoice.original_filename,
                status=result["status"] if result is not None else invoice.status.value,
                message="Invoice processed."
                if result is not None
                else "Invoice uploaded and queued for processing.",
            )
        )
    return responses


@router.get("", response_model=PaginatedResponse)
async def list_invoices(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status: Optional[str] = Query(None),
    source: Optional[str] = Query(None),
    vendor_name: Optional[str] = Query(None),
    needs_review: Optional[bool] = Query(None),
    is_duplicate: Optional[bool] = Query(None),
    approval_status: Optional[str] = Query(None),
    payment_status: Optional[str] = Query(None),
    po_match_status: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    sort_by: str = Query("created_at"),
    sort_order: str = Query("desc"),
    db: AsyncSession = Depends(get_session),
) -> PaginatedResponse:
    """List invoices with filtering, sorting, and pagination."""
    query = (
        select(Invoice)
        .options(selectinload(Invoice.extracted_data))
        .options(selectinload(Invoice.line_items))
        .options(selectinload(Invoice.confidence_scores))
        .options(selectinload(Invoice.processing_logs))
    )

    # Filters
    if status:
        query = query.where(Invoice.status == status)
    if source:
        query = query.where(Invoice.source == source)
    if vendor_name:
        query = query.join(Invoice.extracted_data).where(
            ExtractedData.vendor_name.ilike(f"%{vendor_name}%")
        )
    if needs_review is not None:
        query = query.where(Invoice.needs_review == needs_review)
    if is_duplicate is not None:
        query = query.where(Invoice.is_duplicate == is_duplicate)
    if approval_status:
        query = query.where(Invoice.approval_status == approval_status)
    if payment_status:
        query = query.where(Invoice.payment_status == payment_status)
    if po_match_status:
        query = query.where(Invoice.po_match_status == po_match_status)
    if date_from:
        query = query.where(Invoice.created_at >= datetime.fromisoformat(date_from))
    if date_to:
        query = query.where(Invoice.created_at <= datetime.fromisoformat(date_to))

    # Count total
    count_q = select(func.count()).select_from(query.subquery())
    total = (await db.execute(count_q)).scalar() or 0

    # Sorting
    sort_col = getattr(Invoice, sort_by, Invoice.created_at)
    if sort_order == "asc":
        query = query.order_by(sort_col.asc())
    else:
        query = query.order_by(sort_col.desc())

    # Pagination
    query = query.offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(query)
    invoices = result.unique().scalars().all()

    items = []
    for inv in invoices:
        ed = inv.extracted_data
        items.append(
            InvoiceListResponse(
                id=inv.id,
                status=inv.status.value if hasattr(inv.status, "value") else inv.status,
                source=inv.source.value if hasattr(inv.source, "value") else inv.source,
                original_filename=inv.original_filename,
                file_type=inv.file_type,
                confidence_score=inv.confidence_score,
                needs_review=inv.needs_review,
                is_duplicate=inv.is_duplicate,
                vendor_name=ed.vendor_name if ed else None,
                invoice_number=ed.invoice_number if ed else None,
                grand_total=ed.grand_total if ed else None,
                currency=ed.currency if ed else None,
                created_at=inv.created_at,
            )
        )

    return PaginatedResponse(
        items=[item.model_dump() for item in items],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=max(1, (total + page_size - 1) // page_size),
    )


@router.get("/stats", response_model=DashboardStats)
async def get_dashboard_stats(
    db: AsyncSession = Depends(get_session),
) -> DashboardStats:
    """Get aggregate invoice statistics.

    Returns both summary counts and enhanced analytics (spend trends,
    top vendors, monthly breakdown).
    """
    from datetime import date, timedelta

    # Total counts by status
    status_q = select(Invoice.status, func.count().label("count")).group_by(Invoice.status)
    result = await db.execute(status_q)
    status_counts = {
        row.status.value if hasattr(row.status, "value") else row.status: row.count
        for row in result
    }

    # Total invoices
    total_q = select(func.count()).select_from(Invoice)
    total = (await db.execute(total_q)).scalar() or 0

    # Processed today
    today_q = (
        select(func.count())
        .select_from(Invoice)
        .where(func.date(Invoice.created_at) == func.current_date())
    )
    today = (await db.execute(today_q)).scalar() or 0

    # Average confidence
    conf_q = select(func.avg(Invoice.confidence_score)).where(Invoice.confidence_score.isnot(None))
    avg_conf = (await db.execute(conf_q)).scalar() or 0.0

    # Total amount
    amt_q = select(func.sum(ExtractedData.grand_total))
    total_amt = (await db.execute(amt_q)).scalar() or 0

    # Top vendors (by count, legacy)
    vendor_count_q = (
        select(ExtractedData.vendor_name, func.count().label("count"))
        .group_by(ExtractedData.vendor_name)
        .order_by(func.count().desc())
        .limit(10)
    )
    vendor_result = await db.execute(vendor_count_q)
    top_vendors_by_count = [
        {"name": row.vendor_name, "count": row.count} for row in vendor_result if row.vendor_name
    ]

    # ── Enhanced Analytics ──────────────────────────────────────

    # 1. Total amount by currency
    currency_q = (
        select(
            ExtractedData.currency,
            func.sum(ExtractedData.grand_total).label("total"),
        )
        .where(ExtractedData.currency.isnot(None))
        .group_by(ExtractedData.currency)
    )
    currency_result = await db.execute(currency_q)
    total_amount_by_currency = {
        row.currency: float(row.total) for row in currency_result if row.currency and row.total
    }

    # 2. Average processing time (seconds)
    if db.get_bind().dialect.name == "sqlite":
        elapsed = (
            func.julianday(Invoice.processed_at) - func.julianday(Invoice.created_at)
        ) * 86400
        month_key = func.strftime("%Y-%m", Invoice.created_at)
    else:
        elapsed = func.extract("epoch", Invoice.processed_at - Invoice.created_at)
        month_key = func.to_char(func.date_trunc("month", Invoice.created_at), "YYYY-MM")
    time_q = select(func.avg(elapsed)).where(
        Invoice.processed_at.isnot(None),
        Invoice.status.in_(["done", "needs_review"]),
    )
    time_result = await db.execute(time_q)
    avg_processing_seconds = float(time_result.scalar() or 0.0)

    # 3. Top vendors by total amount (last 90 days)
    ninety_days_ago = date.today() - timedelta(days=90)
    vendor_amt_q = (
        select(
            ExtractedData.vendor_name,
            func.sum(ExtractedData.grand_total).label("total"),
            func.count().label("count"),
        )
        .join(Invoice, Invoice.id == ExtractedData.invoice_id)
        .where(
            ExtractedData.vendor_name.isnot(None),
            Invoice.created_at >= ninety_days_ago,
        )
        .group_by(ExtractedData.vendor_name)
        .order_by(func.sum(ExtractedData.grand_total).desc())
        .limit(10)
    )
    vendor_amt_result = await db.execute(vendor_amt_q)
    top_vendors = [
        {
            "name": row.vendor_name,
            "total": float(row.total) if row.total else 0.0,
            "count": row.count,
        }
        for row in vendor_amt_result
        if row.vendor_name
    ]

    # 4. Monthly spend (last 12 months)
    twelve_months_ago = date.today() - timedelta(days=365)
    monthly_q = (
        select(
            month_key.label("month"),
            func.sum(ExtractedData.grand_total).label("total"),
            func.count().label("count"),
        )
        .outerjoin(ExtractedData, Invoice.id == ExtractedData.invoice_id)
        .where(Invoice.created_at >= twelve_months_ago)
        .group_by(month_key)
        .order_by(month_key)
    )
    monthly_result = await db.execute(monthly_q)
    monthly_spend = [
        {
            "month": row.month,
            "total": float(row.total) if row.total else 0.0,
            "count": row.count,
        }
        for row in monthly_result
        if row.month
    ]

    # 5. Anomaly rate (optional - only if anomaly_score column exists)
    anomaly_rate = None
    try:
        anomaly_q = select(
            func.count().label("total"),
            func.sum(func.cast(Invoice.needs_review, Integer)).label("flagged"),
        )
        anomaly_result = await db.execute(anomaly_q)
        anomaly_row = anomaly_result.one()
        if anomaly_row.total and anomaly_row.total > 0:
            anomaly_rate = round(
                float(anomaly_row.flagged or 0) / float(anomaly_row.total) * 100,
                2,
            )
    except Exception:
        # Column or feature not available — omit
        pass

    return DashboardStats(
        total_invoices=total,
        processed_today=today,
        needs_review=status_counts.get("needs_review", 0),
        failed=status_counts.get("failed", 0),
        average_confidence=float(avg_conf),
        total_amount_processed=total_amt,
        invoices_by_status=status_counts,
        invoices_by_vendor=top_vendors_by_count,
        total_amount_by_currency=total_amount_by_currency,
        avg_processing_time_seconds=avg_processing_seconds,
        top_vendors=top_vendors,
        monthly_spend=monthly_spend,
        anomaly_rate=anomaly_rate,
        operations=await operations_stats(db),
    )


@router.get("/{invoice_id}", response_model=InvoiceResponse)
async def get_invoice(
    invoice_id: uuid.UUID,
    db: AsyncSession = Depends(get_session),
) -> InvoiceResponse:
    """Get full invoice detail with extracted data and line items."""
    result = await db.execute(
        select(Invoice)
        .options(selectinload(Invoice.extracted_data))
        .options(selectinload(Invoice.line_items))
        .options(selectinload(Invoice.confidence_scores))
        .options(selectinload(Invoice.processing_logs))
        .options(selectinload(Invoice.risk_flags))
        .options(selectinload(Invoice.ai_usage))
        .options(selectinload(Invoice.agent_reports))
        .where(Invoice.id == invoice_id)
    )
    invoice = result.scalar_one_or_none()
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice not found")

    # Access relationships (already loaded)
    ed = invoice.extracted_data
    items = invoice.line_items or []
    suggestions = await suggest_accounts(db, invoice)

    record = invoice.vendor_id and await db.get(VendorBankDetails, invoice.vendor_id)
    receipt = (
        await db.execute(
            select(ReceiptMatch, PurchaseOrder.po_number)
            .join(PurchaseOrder, PurchaseOrder.id == ReceiptMatch.po_id)
            .where(ReceiptMatch.invoice_id == invoice.id)
        )
    ).one_or_none()

    return InvoiceResponse(
        ai_usage=usage_totals(invoice.ai_usage),
        agent_report=max(invoice.agent_reports, key=lambda a: (a.created_at, a.id), default=None),
        risk_flags=sorted(invoice.risk_flags, key=lambda flag: (flag.created_at, flag.code)),
        vendor_id=invoice.vendor_id,
        vendor_record_bank=record,
        receipt_match=(
            {
                "po_number": receipt.po_number,
                "status": receipt.ReceiptMatch.status,
                "receipts": receipt.ReceiptMatch.receipts,
                "lines": receipt.ReceiptMatch.lines,
                "issues": receipt.ReceiptMatch.issues,
            }
            if receipt
            else None
        ),
        id=invoice.id,
        organization_id=invoice.organization_id,
        status=invoice.status.value if hasattr(invoice.status, "value") else invoice.status,
        source=invoice.source.value if hasattr(invoice.source, "value") else invoice.source,
        original_filename=invoice.original_filename,
        file_type=invoice.file_type,
        file_size=invoice.file_size,
        confidence_score=invoice.confidence_score,
        needs_review=invoice.needs_review,
        is_duplicate=invoice.is_duplicate,
        error_message=invoice.error_message,
        processed_at=invoice.processed_at,
        created_at=invoice.created_at,
        updated_at=invoice.updated_at,
        extracted_data=ed,
        line_items=[
            LineItemResponse.model_validate(item).model_copy(
                update={"account_suggestion": suggestions.get(item.id)}
            )
            for item in items
        ],
        approval_status=invoice.approval_status.value,
        confidence={
            c.field_name: 1.0 if c.reviewed else c.confidence for c in invoice.confidence_scores
        },
    )


@router.put("/{invoice_id}/lines/{line_id}/account", response_model=LineItemResponse)
async def confirm_line_account(
    invoice_id: uuid.UUID,
    line_id: uuid.UUID,
    request: LineAccountRequest,
    db: AsyncSession = Depends(get_session),
) -> LineItem:
    invoice = await db.get(Invoice, invoice_id, with_for_update=True)
    line = await db.get(LineItem, line_id, with_for_update=True)
    if invoice is None or line is None or line.invoice_id != invoice_id:
        raise HTTPException(404, "Invoice line not found")
    if invoice.xero_invoice_id or invoice.approval_status == ApprovalStatus.rejected:
        raise HTTPException(409, "Account coding is closed for this invoice")
    previous = line.account_code
    if previous != request.account_code:
        line.account_code = request.account_code
        db.add(
            ProcessingLog(
                invoice_id=invoice_id,
                step="account_coding",
                status="confirmed",
                message=f"Line {line.line_number}: {previous or '(blank)'} → {line.account_code}",
            )
        )
        await db.commit()
    return line


@router.get("/{invoice_id}/file", response_class=Response)
async def download_invoice_file(
    invoice_id: uuid.UUID, db: AsyncSession = Depends(get_session)
) -> Response:
    """Download the source document with API-key authentication."""
    from app.core.storage import storage

    invoice = await db.get(Invoice, invoice_id)
    if invoice is None:
        raise HTTPException(status_code=404, detail="Invoice not found")
    try:
        content = await asyncio.to_thread(storage.read, invoice.file_path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Invoice file not found") from exc
    filename = quote(invoice.original_filename, safe="")
    return Response(
        content,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{invoice_id}/pages")
async def invoice_pages(invoice_id: uuid.UUID, db: AsyncSession = Depends(get_session)) -> dict:
    """Return the source document as page images or XML text."""
    from app.core.storage import storage
    from app.services.einvoice import EInvoiceError, find_invoice_xml, xml_preview

    invoice = await db.get(Invoice, invoice_id)
    if invoice is None:
        raise HTTPException(status_code=404, detail="Invoice not found")
    try:
        content = await asyncio.to_thread(storage.read, invoice.file_path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Invoice file not found") from exc
    if invoice.file_type in {"xml", "eml"}:
        try:
            structured = await asyncio.to_thread(find_invoice_xml, content, invoice.file_type)
            if structured is not None:
                xml, embedded = structured
                if not embedded:
                    return {"pages": [], "xml": await asyncio.to_thread(xml_preview, xml)}
        except EInvoiceError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    images = await asyncio.to_thread(convert_to_images, content, invoice.file_type)
    return {
        "pages": [
            f"data:image/{'jpeg' if image[:2] == bytes((255, 216)) else 'png'};base64,"
            + b64encode(image).decode()
            for image in images
        ]
    }


@router.post("/{invoice_id}/investigate", response_model=AgentReportResponse)
async def investigate_invoice(
    invoice_id: uuid.UUID, db: AsyncSession = Depends(get_session)
) -> AgentReport:
    """Ask the exception agent why a held invoice is held. It changes nothing on the invoice."""
    invoice = await load_invoice(db, invoice_id)
    if invoice is None:
        raise HTTPException(status_code=404, detail="Invoice not found")
    held = invoice.status == InvoiceStatus.needs_review or any(
        flag.cleared_at is None for flag in invoice.risk_flags
    )
    if not held:
        raise HTTPException(status_code=409, detail="This invoice is not on hold")
    try:
        return await investigate(db, invoice)
    except AgentError as exc:
        raise HTTPException(status_code=502, detail=f"No result: {exc}") from exc


@router.post("/{invoice_id}/agent-reports/{report_id}/decision", response_model=AgentReportResponse)
async def decide_agent_fix(
    invoice_id: uuid.UUID,
    report_id: uuid.UUID,
    request: AgentFixDecision,
    db: AsyncSession = Depends(get_session),
) -> AgentReport:
    """Record a human decision on the latest proposal for a held invoice."""
    # Serialize decisions before reading the report and current values on SQLite and PostgreSQL.
    await db.execute(
        update(Invoice).where(Invoice.id == invoice_id).values(updated_at=Invoice.updated_at)
    )
    invoice = await db.scalar(
        select(Invoice)
        .where(Invoice.id == invoice_id)
        .options(selectinload(Invoice.extracted_data), selectinload(Invoice.line_items))
        .execution_options(populate_existing=True)
    )
    report = await db.get(AgentReport, report_id, populate_existing=True)
    if invoice is None or report is None or report.invoice_id != invoice_id:
        raise HTTPException(404, "Invoice or proposal not found")
    latest_id = await db.scalar(
        select(AgentReport.id)
        .where(AgentReport.invoice_id == invoice_id)
        .order_by(AgentReport.created_at.desc(), AgentReport.id.desc())
        .limit(1)
    )
    if report.id != latest_id or report.decision is not None or not report.changes:
        raise HTTPException(409, "This proposal is no longer available for a decision")
    if (
        invoice.approval_status != ApprovalStatus.pending_approval
        or invoice.xero_invoice_id
        or (invoice.status != InvoiceStatus.needs_review and not await open_flags(db, invoice_id))
    ):
        raise HTTPException(409, "This invoice is no longer awaiting review")

    audit = {"report_id": str(report.id), "decided_by": request.decided_by}
    if request.decision == "approve":
        corrections = []
        for change in report.changes:
            correction = AgentCorrection.model_validate(change)
            previous = getattr(invoice.extracted_data, correction.field_name, None)
            if (str(previous) if previous is not None else None) != change["previous_value"]:
                raise HTTPException(409, "A proposed field has changed. Investigate again.")
            correction.reviewer_notes = f"Accepted by {request.decided_by} from report {report.id}"
            corrections.append(correction)

        ed = await _apply_field_corrections(db, invoice, corrections)
        await db.flush()
        validation = validate_extraction(
            ExtractedDataResponse.model_validate(ed).model_dump(),
            [{"net_amount": line.net_amount} for line in invoice.line_items],
        )
        invoice.confidence_score = validation["overall_confidence"]
        invoice.status = InvoiceStatus.needs_review
        invoice.needs_review = True
        await match_purchase_order(str(invoice_id), db, receipts_only=True)
        await run_risk_checks(db, invoice_id)
        audit.update(
            changes=report.changes,
            validation_errors=validation["validation_errors"],
            validation_warnings=validation["validation_warnings"],
        )

    report.decision = request.decision
    db.add(
        ProcessingLog(
            invoice_id=invoice_id,
            step="agent_fix",
            status="applied" if request.decision == "approve" else "rejected",
            message=json.dumps(audit),
        )
    )
    await db.commit()
    return report


@router.post("/{invoice_id}/approve")
async def approve(invoice_id: uuid.UUID, db: AsyncSession = Depends(get_session)) -> dict:
    return await _decide(db, invoice_id, ApprovalStatus.approved)


@router.post("/{invoice_id}/reject")
async def reject(invoice_id: uuid.UUID, db: AsyncSession = Depends(get_session)) -> dict:
    return await _decide(db, invoice_id, ApprovalStatus.rejected)


async def _decide(db: AsyncSession, invoice_id: uuid.UUID, decision: ApprovalStatus) -> dict:
    invoice = await db.get(Invoice, invoice_id)
    if invoice is None:
        raise HTTPException(status_code=404, detail="Invoice not found")
    if invoice.approval_status in (ApprovalStatus.approved, ApprovalStatus.rejected):
        raise HTTPException(status_code=409, detail="This invoice already has a decision")
    if decision == ApprovalStatus.approved and invoice.status != InvoiceStatus.done:
        raise HTTPException(status_code=409, detail="Review the invoice before approving it")
    if decision == ApprovalStatus.approved and await open_flags(db, invoice_id):
        raise HTTPException(status_code=409, detail="Clear the risk flags before approving")

    invoice.approval_status = decision
    # Links already sent by email must not change the decision afterwards.
    await db.execute(
        update(ApprovalToken)
        .where(ApprovalToken.invoice_id == invoice_id, ApprovalToken.used_at.is_(None))
        .values(used_at=datetime.utcnow(), action=decision.value)
    )
    db.add(
        ProcessingLog(
            invoice_id=invoice_id,
            step="approval",
            status=decision.value,
            message=f"Invoice {decision.value} on the review screen",
        )
    )
    await db.commit()
    await send_approval_webhook(str(invoice_id), decision.value)
    return {"invoice_id": str(invoice_id), "approval_status": decision.value}


@router.patch("/{invoice_id}/review", response_model=ReviewResponse)
async def review_invoice(
    invoice_id: uuid.UUID,
    request: ReviewRequest,
    db: AsyncSession = Depends(get_session),
) -> ReviewResponse:
    """Human review: correct extracted fields and confirm."""
    result = await db.execute(
        select(Invoice)
        .where(Invoice.id == invoice_id)
        .options(selectinload(Invoice.extracted_data), selectinload(Invoice.line_items))
    )
    invoice = result.scalar_one_or_none()
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice not found")

    ed = await _apply_field_corrections(db, invoice, request.corrections)
    if ed is None or not ed.vendor_name or ed.grand_total is None:
        # The raised error rolls back the corrections above.
        raise HTTPException(422, "Fill in at least vendor name and grand total first")

    corrections_applied = len(request.corrections)

    # A corrected vendor name may now belong to another vendor record.
    if any(c.field_name == "vendor_name" for c in request.corrections):
        invoice.vendor_id = ed.vendor_id = None
        await db.flush()
        await match_vendor(str(invoice_id), db)

    # Mark as done
    invoice.status = InvoiceStatus.done
    invoice.needs_review = False
    invoice.confidence_score = 1.0

    # Log review action
    db.add(
        ProcessingLog(
            invoice_id=invoice_id,
            step="review",
            status="success",
            message=f"Human review: {corrections_applied} corrections applied",
        )
    )
    # Runs on the corrected values. Open flags put the invoice back on hold.
    if not invoice.xero_invoice_id and invoice.approval_status != ApprovalStatus.rejected:
        await match_purchase_order(str(invoice_id), db, receipts_only=True)
    await run_risk_checks(db, invoice_id)

    if settings.xero_enabled and invoice.status == InvoiceStatus.done:
        from app.services.xero_sync import push_invoice_to_xero

        await db.commit()
        try:
            await push_invoice_to_xero(db, invoice)
            await db.commit()
        except Exception as exc:
            await db.rollback()
            logger.warning("Xero bill sync failed after review of %s: %s", invoice_id, exc)
            await db.refresh(invoice, ["status"])

    return ReviewResponse(
        invoice_id=invoice_id,
        status=invoice.status.value,
        corrections_applied=corrections_applied,
    )


async def _apply_field_corrections(
    db: AsyncSession, invoice: Invoice, corrections: list[FieldCorrection]
) -> ExtractedData | None:
    if corrections and invoice.extracted_data is None:
        invoice.extracted_data = ExtractedData()
    ed = invoice.extracted_data
    for correction in corrections:
        field = correction.field_name
        value = correction.corrected_value
        previous = getattr(ed, field)
        confidence = await db.scalar(
            select(ExtractionConfidence).where(
                ExtractionConfidence.invoice_id == invoice.id,
                ExtractionConfidence.field_name == field,
            )
        )
        if confidence is None:
            confidence = ExtractionConfidence(
                invoice_id=invoice.id,
                field_name=field,
                value=str(previous) if previous is not None else None,
                confidence=1.0,
                method="rule",
            )
            db.add(confidence)
        confidence.corrected_value = str(value) if value is not None else None
        confidence.reviewed = True
        confidence.reviewer_notes = correction.reviewer_notes
        setattr(ed, field, value)
        if field == "due_date":
            invoice.due_date = value
    return ed


@router.post("/{invoice_id}/flags/{flag_id}/clear", response_model=RiskFlagResponse)
async def clear_flag(
    invoice_id: uuid.UUID,
    flag_id: uuid.UUID,
    request: ClearFlagRequest,
    db: AsyncSession = Depends(get_session),
) -> RiskFlag:
    """A named person accepts one finding. The invoice still needs its normal review."""
    flag = await db.get(RiskFlag, flag_id)
    if flag is None or flag.invoice_id != invoice_id:
        raise HTTPException(status_code=404, detail="Flag not found")
    if flag.cleared_at is not None:
        raise HTTPException(status_code=409, detail="This flag is already cleared")

    flag.cleared_at = datetime.utcnow()
    flag.cleared_by = request.cleared_by
    flag.note = request.note
    db.add(
        ProcessingLog(
            invoice_id=invoice_id,
            step="risk",
            status="cleared",
            message=f"Cleared by {request.cleared_by}: {flag.reason}"
            + (f". Note: {request.note}" if request.note else ""),
        )
    )
    await db.flush()
    invoice = await db.get(Invoice, invoice_id)
    invoice.is_duplicate = any(f.code in DUPLICATE_CODES for f in await open_flags(db, invoice_id))
    await db.commit()
    return flag


@router.post("/{invoice_id}/reprocess")
async def reprocess_invoice(
    invoice_id: uuid.UUID,
    db: AsyncSession = Depends(get_session),
) -> dict:
    """Re-run the extraction pipeline on an invoice."""
    result = await db.execute(select(Invoice).where(Invoice.id == invoice_id))
    invoice = result.scalar_one_or_none()
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice not found")

    # Reset status
    invoice.status = InvoiceStatus.pending
    invoice.confidence_score = None
    invoice.needs_review = False
    invoice.error_message = None

    # Log
    db.add(
        ProcessingLog(
            invoice_id=invoice_id,
            step="reprocess",
            status="started",
            message="Reprocessing requested",
        )
    )

    await db.commit()
    result = await dispatch_invoice(str(invoice_id))
    if result is not None:
        return {
            "message": "Reprocessing finished",
            "invoice_id": str(invoice_id),
            "status": result["status"],
        }

    return {"message": "Reprocessing queued", "invoice_id": str(invoice_id)}


@router.delete("/{invoice_id}")
async def delete_invoice(
    invoice_id: uuid.UUID,
    db: AsyncSession = Depends(get_session),
) -> dict:
    """Delete an invoice and its associated data."""
    result = await db.execute(select(Invoice).where(Invoice.id == invoice_id))
    invoice = result.scalar_one_or_none()
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice not found")

    # Delete file from storage
    from app.core.storage import storage

    try:
        storage.delete(invoice.file_path)
    except Exception:
        pass

    await db.delete(invoice)
    return {"message": "Invoice deleted", "invoice_id": str(invoice_id)}


@router.get("/{invoice_id}/log", response_model=list[ProcessingLogResponse])
async def get_invoice_log(
    invoice_id: uuid.UUID,
    db: AsyncSession = Depends(get_session),
) -> list[ProcessingLogResponse]:
    """Get processing log for an invoice."""
    result = await db.execute(
        select(ProcessingLog)
        .where(ProcessingLog.invoice_id == invoice_id)
        .order_by(ProcessingLog.created_at.asc())
    )
    logs = result.scalars().all()
    return [ProcessingLogResponse.model_validate(log) for log in logs]
