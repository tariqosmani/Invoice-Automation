"""Celery worker — async invoice processing pipeline."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import datetime

from celery import Celery
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import settings
from app.core.storage import storage
from app.models.invoice import Invoice, InvoiceStatus

# Celery app
celery_app = Celery(
    "invoice_processor",
    broker=settings.redis_url,
    backend=settings.redis_url,
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_track_started=True,
    task_soft_time_limit=600,
    task_time_limit=900,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    beat_schedule={
        "check-email": {
            "task": "check_email",
            "schedule": 300.0,  # Every 5 minutes
        },
        "cleanup-temp": {
            "task": "cleanup_temp",
            "schedule": 3600.0,  # Every hour
        },
        "check-payment-due-dates": {
            "task": "check_payment_due_dates",
            "schedule": 86400.0,  # Every 24 hours
        },
    },
)

logger = logging.getLogger(__name__)


async def _run_pipeline(invoice_id: str) -> dict:
    """Execute the full processing pipeline for one invoice."""
    from app.database import async_session_factory

    async with async_session_factory() as session:
        invoice = await session.get(Invoice, uuid.UUID(invoice_id))
        if invoice is None:
            raise ValueError(f"Invoice {invoice_id} not found")
        return await _process_invoice(invoice_id, invoice, session)


async def _process_invoice(invoice_id: str, invoice: Invoice, session: AsyncSession) -> dict:
    from app.services.dashboard import record_ai_usage

    async with record_ai_usage(session, invoice_id):
        return await _run_steps(invoice_id, invoice, session)


async def _run_steps(invoice_id: str, invoice: Invoice, session: AsyncSession) -> dict:
    result = {"status": "done", "confidence": 0.0, "errors": []}

    try:
        # ── Step 1: Mark as processing ──
        await _log_step(session, invoice_id, "pipeline", "started", "Processing started")
        invoice.status = InvoiceStatus.processing
        await session.commit()
        step_start = time.time()

        # ── Steps 2–3: Structured extraction or visual preprocessing and extraction ──
        from app.services.einvoice import EInvoiceError, extract_einvoice
        from app.services.extractor import InvalidExtractionError, extract_invoice_data
        from app.services.preprocessor import convert_to_images

        step = "preprocessing"
        try:
            file_bytes = await asyncio.to_thread(storage.read, invoice.file_path)
            structured = await asyncio.to_thread(extract_einvoice, file_bytes, invoice.file_type)
            if structured is not None:
                document_format, extraction = structured
                method = f"from {document_format} XML"
            else:
                await _log_step(
                    session,
                    invoice_id,
                    step,
                    "started",
                    f"Converting {invoice.file_type} ({len(file_bytes)} bytes)",
                )
                images = await asyncio.to_thread(convert_to_images, file_bytes, invoice.file_type)
                await _log_step(
                    session, invoice_id, step, "success", f"Converted to {len(images)} image(s)"
                )
                step = "extraction"
                extraction = await asyncio.to_thread(extract_invoice_data, images)
                method = "with the vision model"
            step = "extraction"
            await _log_step(
                session,
                invoice_id,
                step,
                "success",
                f"Extracted {len(extraction['line_items'])} line items {method}",
            )
        except (EInvoiceError, InvalidExtractionError) as exc:
            invoice.status = InvoiceStatus.needs_review
            invoice.needs_review = True
            invoice.error_message = str(exc)
            invoice.confidence_score = 0.0
            await _log_step(session, invoice_id, "extraction", "needs_review", str(exc))
            return {
                "status": "needs_review",
                "confidence": 0.0,
                "needs_review": True,
                "errors": [str(exc)],
            }
        except Exception as exc:
            await session.rollback()
            await _log_step(session, invoice_id, step, "failed", str(exc))
            raise

        # ── Step 4: Validation ──
        try:
            from app.services.validator import validate_extraction

            validation = validate_extraction(
                extraction["extracted_data"],
                extraction["line_items"],
            )

            await _log_step(
                session,
                invoice_id,
                "validation",
                "success",
                f"Confidence: {validation['overall_confidence']:.2f}, "
                f"Errors: {len(validation['validation_errors'])}, "
                f"Warnings: {len(validation['validation_warnings'])}. "
                + "; ".join(validation["validation_errors"] + validation["validation_warnings"]),
            )
        except Exception as exc:
            await session.rollback()
            await _log_step(session, invoice_id, "validation", "failed", str(exc))
            raise

        # ── Step 5: Save to database ──
        try:
            await _save_extraction_results(session, invoice_id, extraction, validation)
            # Load the new extraction rows after any previous results have been replaced.
            invoice = await _load_invoice_with_extraction(session, invoice_id)
            await _log_step(session, invoice_id, "save", "success", "Data saved to database")
        except Exception as exc:
            await session.rollback()
            await _log_step(session, invoice_id, "save", "failed", str(exc))
            raise

        # ── Step 6: Vendor Matching ──
        try:
            from app.services.vendor_matching import match_vendor

            vendor_result = await match_vendor(invoice_id, session)
            result["vendor_match"] = vendor_result
        except Exception as exc:
            await session.rollback()
            logger.warning("Vendor matching failed (non-fatal): %s", exc)
            await _log_step(session, invoice_id, "vendor_matching", "failed", str(exc))
            invoice = await _load_invoice_with_extraction(session, invoice_id)

        # ── Step 7: PO / 3-Way Matching ──
        from app.services.po_matching import match_purchase_order

        result["po_match"] = await match_purchase_order(invoice_id, session)

        # ── Step 8: Payment Terms Parsing ──
        try:
            from datetime import date

            from app.services.payment_terms import parse_payment_terms

            ed = invoice.extracted_data
            invoice.due_date = ed.due_date if ed else None
            if ed and ed.payment_terms:
                if invoice.due_date is None:
                    parsed = parse_payment_terms(ed.payment_terms, ed.issue_date or date.today())
                    if parsed.get("due_date"):
                        invoice.due_date = date.fromisoformat(parsed["due_date"])
                invoice.payment_status = "unpaid"
                await _log_step(
                    session,
                    invoice_id,
                    "payment_terms",
                    "success",
                    f"Due date: {invoice.due_date}",
                )
        except Exception as exc:
            await session.rollback()
            logger.warning("Payment terms parsing failed (non-fatal): %s", exc)
            await _log_step(session, invoice_id, "payment_terms", "failed", str(exc))
            invoice = await _load_invoice_with_extraction(session, invoice_id)

        # ── Step 8b: Risk checks ──
        # Not wrapped in try: if the checks cannot run, the invoice must not go through.
        from app.services.risk import run_risk_checks

        flags = await run_risk_checks(session, invoice.id)
        await _log_step(session, invoice_id, "risk", "success", f"{len(flags)} open flag(s)")

        # ── Step 9: Approval Workflow ──
        try:
            from app.models.approval_token import ApprovalToken
            from app.models.invoice import ApprovalStatus
            from app.models.processing_log import ProcessingLog
            from app.services.approval import create_approval_token, send_approval_email

            threshold = settings.approval_threshold
            grand_total = None
            if invoice.extracted_data and invoice.extracted_data.grand_total is not None:
                grand_total = float(invoice.extracted_data.grand_total)

            # If threshold is 0, ALL invoices need approval
            # If threshold > 0, only invoices above that amount need approval
            needs_approval = threshold == 0 or (grand_total is not None and grand_total > threshold)

            if flags or invoice.status == InvoiceStatus.needs_review:
                result["approval"] = {"status": "held"}
            elif invoice.approval_status in (ApprovalStatus.approved, ApprovalStatus.rejected):
                result["approval"] = {"status": invoice.approval_status.value}
            elif needs_approval:
                token = await session.scalar(
                    select(ApprovalToken.token)
                    .where(
                        ApprovalToken.invoice_id == invoice.id,
                        ApprovalToken.used_at.is_(None),
                        ApprovalToken.expires_at > datetime.utcnow(),
                    )
                    .order_by(ApprovalToken.expires_at.desc())
                    .limit(1)
                )
                if token is None:
                    token = await create_approval_token(
                        session, invoice.id, settings.approval_recipient_email
                    )
                    ed = invoice.extracted_data
                    send_approval_email(
                        token,
                        invoice.id,
                        grand_total,
                        ed.vendor_name if ed else None,
                        settings.approval_recipient_email,
                    )
                invoice.approval_status = ApprovalStatus.pending_approval
                result["approval"] = {"status": "pending", "token": token[:8] + "..."}
            else:
                if invoice.approval_status != ApprovalStatus.auto_approved:
                    # Saved with the next log entry. The dashboard reads the approval time here.
                    session.add(
                        ProcessingLog(
                            invoice_id=invoice.id,
                            step="approval",
                            status="auto_approved",
                            message="Approved automatically",
                        )
                    )
                invoice.approval_status = ApprovalStatus.auto_approved
                result["approval"] = {"status": "auto_approved"}
        except Exception as exc:
            await session.rollback()
            logger.warning("Approval workflow failed (non-fatal): %s", exc)
            invoice = await _load_invoice_with_extraction(session, invoice_id)
            invoice.status = InvoiceStatus.needs_review
            await _log_step(session, invoice_id, "approval", "failed", str(exc))

        # ── Done ──
        # Don't override status if PO matching already set it to needs_review
        if invoice.status != InvoiceStatus.needs_review:
            invoice.status = (
                InvoiceStatus.needs_review if validation["needs_review"] else InvoiceStatus.done
            )
        invoice.confidence_score = validation["overall_confidence"]
        invoice.needs_review = invoice.status == InvoiceStatus.needs_review
        invoice.error_message = None
        invoice.processed_at = datetime.utcnow()

        result["confidence"] = validation["overall_confidence"]
        result["status"] = invoice.status.value
        result["needs_review"] = invoice.needs_review

        await _log_step(
            session,
            invoice_id,
            "pipeline",
            "success",
            f"Completed in {time.time() - step_start:.1f}s",
        )

        if settings.xero_enabled and invoice.status == InvoiceStatus.done:
            from app.services.xero_sync import push_invoice_to_xero

            try:
                invoice = await _load_invoice_with_extraction(session, invoice_id)
                xero_id = await push_invoice_to_xero(session, invoice)
                if xero_id:
                    await _log_step(
                        session, invoice_id, "xero_sync", "success", f"Bill ID {xero_id}"
                    )
                else:
                    await session.commit()
            except Exception as exc:
                await session.rollback()
                logger.warning("Xero bill sync failed for %s: %s", invoice_id, exc)
                invoice = await _load_invoice_with_extraction(session, invoice_id)

        result["status"] = invoice.status.value
        result["needs_review"] = invoice.needs_review
        if invoice.error_message:
            result["errors"].append(invoice.error_message)

        # ── Step 10: Webhook notification ──
        try:
            if settings.run_pipeline_inline:
                await _deliver_webhook_inline(invoice_id)
            else:
                deliver_webhook_task.delay(invoice_id)
        except Exception as exc:
            logger.warning("Webhook dispatch failed (non-fatal): %s", exc)

        # ── Step 11: Airtable sync ──
        if settings.airtable_sync_enabled:
            try:
                invoice = await _load_invoice_with_extraction(session, invoice_id)
                await _sync_invoice_to_airtable(invoice)
            except Exception as exc:
                logger.warning("Airtable sync failed (non-fatal): %s", exc)

    except Exception as exc:
        await session.rollback()
        await session.refresh(invoice)
        invoice.status = InvoiceStatus.failed
        invoice.error_message = str(exc)
        invoice.needs_review = True

        await _log_step(session, invoice_id, "pipeline", "failed", str(exc))
        result["status"] = "failed"
        result["errors"].append(str(exc))
        logger.exception("Pipeline failed for invoice %s", invoice_id)

    return result


async def _load_invoice_with_extraction(session: AsyncSession, invoice_id: str) -> Invoice:
    result = await session.scalars(
        select(Invoice)
        .where(Invoice.id == uuid.UUID(invoice_id))
        .options(selectinload(Invoice.extracted_data), selectinload(Invoice.line_items))
        .execution_options(populate_existing=True)
    )
    return result.one()


async def _log_step(session, invoice_id: str, step: str, status: str, message: str):
    """Create a processing log entry."""
    from app.models.processing_log import ProcessingLog

    log = ProcessingLog(
        invoice_id=uuid.UUID(invoice_id),
        step=step,
        status=status,
        message=message,
    )
    session.add(log)
    await session.commit()


async def _save_extraction_results(session, invoice_id: str, extraction: dict, validation: dict):
    """Save extraction results to the database."""
    from app.models.extracted_data import ExtractedData
    from app.models.extraction_confidence import ExtractionConfidence
    from app.models.line_item import LineItem

    inv_uuid = uuid.UUID(invoice_id)

    # Delete existing results (for reprocess)
    existing = await session.execute(
        select(ExtractedData).where(ExtractedData.invoice_id == inv_uuid)
    )
    if ed := existing.scalar_one_or_none():
        await session.delete(ed)

    existing_items = await session.execute(select(LineItem).where(LineItem.invoice_id == inv_uuid))
    confirmed_accounts = {}
    for item in existing_items.scalars().all():
        if item.account_code:
            confirmed_accounts[item.line_number, item.item_code, item.description] = (
                item.account_code
            )
        await session.delete(item)

    existing_conf = await session.execute(
        select(ExtractionConfidence).where(ExtractionConfidence.invoice_id == inv_uuid)
    )
    for conf in existing_conf.scalars().all():
        await session.delete(conf)

    await session.flush()

    # Save extracted data
    ed_data = extraction["extracted_data"]
    ed = ExtractedData(
        invoice_id=inv_uuid,
        **ed_data,
        raw_extraction=extraction.get("raw_extraction"),
    )
    session.add(ed)

    # Save line items
    for item_data in extraction["line_items"]:
        li = LineItem(invoice_id=inv_uuid, **item_data)
        li.account_code = confirmed_accounts.get((li.line_number, li.item_code, li.description))
        session.add(li)

    # Save confidence scores
    for conf_data in extraction.get("confidence_scores", []):
        conf = ExtractionConfidence(
            invoice_id=inv_uuid,
            field_name=conf_data.get("field_name", "unknown"),
            value=str(conf_data.get("value", "")),
            confidence=conf_data.get("confidence", 0.0),
            method=conf_data.get("method", "llm"),
        )
        session.add(conf)

    await session.flush()


async def _sync_invoice_to_airtable(invoice: Invoice) -> None:
    """Push the saved invoice to Airtable without blocking the event loop."""
    from app.services.airtable_sync import sync_invoice

    # Build a dict representation for the sync service
    ed = invoice.extracted_data
    items = invoice.line_items or []

    invoice_dict = {
        "id": str(invoice.id),
        "status": (invoice.status.value if hasattr(invoice.status, "value") else invoice.status),
        "source": (invoice.source.value if hasattr(invoice.source, "value") else invoice.source),
        "original_filename": invoice.original_filename,
        "file_type": invoice.file_type,
        "file_size": invoice.file_size,
        "confidence_score": invoice.confidence_score,
        "needs_review": invoice.needs_review,
        "is_duplicate": invoice.is_duplicate,
        "error_message": invoice.error_message,
        "processed_at": invoice.processed_at,
        "created_at": invoice.created_at,
        "updated_at": invoice.updated_at,
    }

    if ed:
        extracted_dict = {
            "invoice_number": ed.invoice_number,
            "invoice_type": ed.invoice_type,
            "issue_date": ed.issue_date,
            "due_date": ed.due_date,
            "period_start": ed.period_start,
            "period_end": ed.period_end,
            "currency": ed.currency,
            "language": ed.language,
            "payment_terms": ed.payment_terms,
            "po_number": ed.po_number,
            "notes": ed.notes,
            "vendor_name": ed.vendor_name,
            "vendor_address": ed.vendor_address,
            "vendor_tax_id": ed.vendor_tax_id,
            "vendor_email": ed.vendor_email,
            "vendor_phone": ed.vendor_phone,
            "vendor_bank_name": ed.vendor_bank_name,
            "vendor_bank_account": ed.vendor_bank_account,
            "vendor_bank_iban": ed.vendor_bank_iban,
            "vendor_bank_swift": ed.vendor_bank_swift,
            "customer_name": ed.customer_name,
            "customer_address": ed.customer_address,
            "customer_tax_id": ed.customer_tax_id,
            "subtotal": ed.subtotal,
            "tax_total": ed.tax_total,
            "discount_total": ed.discount_total,
            "grand_total": ed.grand_total,
            "amount_due": ed.amount_due,
            "amount_paid": ed.amount_paid,
        }
        invoice_dict["extracted_data"] = extracted_dict

    if items:
        invoice_dict["line_items"] = [
            {
                "line_number": item.line_number,
                "description": item.description,
                "quantity": item.quantity,
                "unit": item.unit,
                "unit_price": item.unit_price,
                "tax_rate": item.tax_rate,
                "tax_amount": item.tax_amount,
                "discount_amount": item.discount_amount,
                "net_amount": item.net_amount,
                "gross_amount": item.gross_amount,
                "item_code": item.item_code,
            }
            for item in items
        ]

    await asyncio.to_thread(sync_invoice, invoice_dict)


# ─── Webhook Delivery (Celery Task) ──────────────────────────────


async def _record_webhook_delivery(
    invoice_id: str,
    webhook_url: str,
    event_type: str,
    organization_id: uuid.UUID | None,
    attempt_number: int,
    status: str,
    response_code: int | None = None,
    response_body: str | None = None,
    error_message: str | None = None,
) -> None:
    """Record a webhook delivery attempt in the database."""
    from app.database import async_session_factory
    from app.models.webhook_delivery import WebhookDelivery

    async with async_session_factory() as session:
        delivery = WebhookDelivery(
            invoice_id=uuid.UUID(invoice_id),
            organization_id=organization_id,
            webhook_url=webhook_url,
            event_type=event_type,
            attempt_number=attempt_number,
            status=status,
            response_code=response_code,
            response_body=response_body,
            error_message=error_message,
            attempted_at=datetime.utcnow(),
            delivered_at=datetime.utcnow() if status == "delivered" else None,
        )
        session.add(delivery)
        await session.commit()


async def _send_admin_dead_letter_alert(invoice_id: str, webhook_url: str, error: str) -> None:
    """Send an email alert to the admin about a dead-lettered webhook."""
    recipient = settings.admin_email
    if not recipient:
        logger.warning(
            "Dead-letter alert not sent: ADMIN_EMAIL not configured (invoice=%s webhook=%s)",
            invoice_id,
            webhook_url,
        )
        return

    subject = f"[Invoice Processor] Webhook Dead Letter - Invoice {invoice_id[:8]}"
    body = (
        f"Webhook delivery has permanently failed after max retries.\n\n"
        f"Invoice ID: {invoice_id}\n"
        f"Webhook URL: {webhook_url}\n"
        f"Last error: {error}\n\n"
        f"The webhook has been moved to dead-letter status."
    )

    try:
        import smtplib
        from email.message import EmailMessage

        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = settings.approval_from_email
        msg["To"] = recipient
        msg.set_content(body)

        if settings.smtp_host:
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10.0) as smtp:
                if settings.smtp_tls:
                    smtp.starttls()
                if settings.smtp_user:
                    smtp.login(settings.smtp_user, settings.smtp_pass or "")
                smtp.send_message(msg)
            logger.info(
                "Dead-letter alert sent to %s for invoice %s",
                recipient,
                invoice_id,
            )
        else:
            logger.warning(
                "SMTP not configured; dead-letter alert would have been sent to %s. "
                "Subject: %s Body: %s",
                recipient,
                subject,
                body,
            )
    except Exception as exc:
        logger.warning("Failed to send dead-letter alert email: %s", exc)


WEBHOOK_MAX_RETRIES = 5


async def _deliver_webhook_attempt(
    invoice_id: str, attempt: int, is_last_attempt: bool
) -> dict | None:
    from app.database import async_session_factory
    from app.models.organization import DEFAULT_ORGANIZATION_ID, Organization
    from app.services.webhook_delivery import send_webhook

    webhook_url = None
    organization_id = None
    event = "invoice.processed"
    try:
        async with async_session_factory() as session:
            invoice = await _load_invoice_with_extraction(session, invoice_id)
            organization_id = invoice.organization_id or DEFAULT_ORGANIZATION_ID
            org = await session.get(Organization, organization_id)
            if not org or not org.webhook_url:
                return None
            webhook_url = org.webhook_url
            secret = (org.settings or {}).get("webhook_secret")
            ed = invoice.extracted_data
            event = "invoice.needs_review" if invoice.needs_review else "invoice.processed"
            payload = {
                "event": event,
                "invoice_id": invoice_id,
                "confidence": invoice.confidence_score,
                "needs_review": invoice.needs_review,
                "extracted": {
                    "invoice_number": ed.invoice_number if ed else None,
                    "vendor_name": ed.vendor_name if ed else None,
                    "grand_total": str(ed.grand_total) if ed and ed.grand_total is not None else "",
                    "currency": ed.currency if ed else None,
                    "line_items_count": len(invoice.line_items),
                },
                "timestamp": datetime.utcnow().isoformat(),
            }

        resp = await send_webhook(webhook_url, payload, secret)

        await _record_webhook_delivery(
            invoice_id=invoice_id,
            organization_id=organization_id,
            webhook_url=webhook_url,
            event_type=event,
            attempt_number=attempt,
            status="delivered",
            response_code=resp.status_code,
            response_body=resp.text[:2000],
        )
    except Exception as exc:
        error = str(exc)[:500]
        try:
            await _record_webhook_delivery(
                invoice_id=invoice_id,
                organization_id=organization_id,
                webhook_url=webhook_url or "unknown",
                event_type=event,
                attempt_number=attempt,
                status="dead_letter" if is_last_attempt else "failed",
                error_message=error,
            )
        except Exception as log_exc:
            logger.warning("Failed to record webhook delivery attempt: %s", log_exc)
        if is_last_attempt:
            await _send_admin_dead_letter_alert(invoice_id, webhook_url or "unknown", error)
        logger.warning("Webhook attempt %d failed for invoice %s: %s", attempt, invoice_id, error)
        raise

    logger.info("Webhook delivered for invoice %s (attempt %d)", invoice_id, attempt)
    return {"status": "delivered", "attempt": attempt}


async def _deliver_webhook_inline(invoice_id: str) -> dict | None:
    for attempt in range(1, WEBHOOK_MAX_RETRIES + 2):
        is_last_attempt = attempt > WEBHOOK_MAX_RETRIES
        try:
            return await _deliver_webhook_attempt(invoice_id, attempt, is_last_attempt)
        except Exception:
            if is_last_attempt:
                raise
            await asyncio.sleep(2 ** (attempt - 1))


@celery_app.task(
    bind=True,
    name="deliver_webhook",
    autoretry_for=(Exception,),
    max_retries=WEBHOOK_MAX_RETRIES,
    retry_backoff=True,
    retry_backoff_max=300,
    acks_late=True,
)
def deliver_webhook_task(self, invoice_id: str) -> dict | None:
    """Deliver a webhook using the same attempt logic as inline processing."""
    return asyncio.run(
        _deliver_webhook_attempt(
            invoice_id, self.request.retries + 1, self.request.retries >= self.max_retries
        )
    )


async def dispatch_invoice(invoice_id: str) -> dict | None:
    """Run or enqueue an invoice after its database transaction is committed."""
    if settings.run_pipeline_inline:
        return await _run_pipeline(invoice_id)
    process_invoice_task.delay(invoice_id)
    return None


# ─── Celery Tasks ─────────────────────────────────────────────────


@celery_app.task(bind=True, name="process_invoice", max_retries=3)
def process_invoice_task(self, invoice_id: str):
    """Process a single invoice through the full pipeline."""
    try:
        result = asyncio.run(_run_pipeline(invoice_id))
        logger.info(
            "Invoice %s processed: status=%s confidence=%.2f",
            invoice_id,
            result["status"],
            result["confidence"],
        )
        return result
    except Exception as exc:
        logger.exception("Fatal error processing invoice %s", invoice_id)
        raise self.retry(exc=exc, countdown=60)


@celery_app.task(name="check_email")
def check_email_task():
    """Poll configured IMAP inbox for new invoice emails."""
    from app.services.email_monitor import check_email_inbox

    asyncio.run(check_email_inbox())


@celery_app.task(name="cleanup_temp")
def cleanup_temp_task():
    """Clean up temporary files older than 24 hours."""
    import os
    import tempfile
    import time

    now = time.time()
    temp_dir = tempfile.gettempdir()
    for f in os.listdir(temp_dir):
        fpath = os.path.join(temp_dir, f)
        if f.startswith("invoice_") and os.path.isfile(fpath):
            if now - os.path.getmtime(fpath) > 86400:
                try:
                    os.unlink(fpath)
                except Exception:
                    pass


@celery_app.task(name="check_payment_due_dates")
def check_payment_due_dates_task():
    """Daily task: update overdue invoices and send payment reminders.

    - Invoices where due_date < today → payment_status = "overdue"
    - Invoices where due_date = today + 3 days → send reminder email
    """
    import asyncio

    asyncio.run(_run_payment_due_date_check())


async def _run_payment_due_date_check():
    """Check all unpaid invoices and update payment statuses."""
    from datetime import date, timedelta

    from sqlalchemy import or_, select
    from sqlalchemy.orm import selectinload

    from app.database import async_session_factory
    from app.models.invoice import Invoice, PaymentStatus
    from app.models.processing_log import ProcessingLog

    today = date.today()
    reminder_date = today + timedelta(days=3)

    async with async_session_factory() as session:
        # Find all unpaid invoices with a due date
        result = await session.execute(
            select(Invoice)
            .options(selectinload(Invoice.extracted_data))
            .where(
                Invoice.due_date.isnot(None),
                or_(
                    Invoice.payment_status == PaymentStatus.unpaid,
                    Invoice.payment_status.is_(None),
                ),
            )
        )
        invoices = result.scalars().all()

        for invoice in invoices:
            try:
                if invoice.due_date and invoice.due_date < today:
                    # Mark as overdue
                    invoice.payment_status = PaymentStatus.overdue
                    log = ProcessingLog(
                        invoice_id=invoice.id,
                        step="payment_check",
                        status="overdue",
                        message=f"Payment overdue since {invoice.due_date}",
                    )
                    session.add(log)
                    logger.info(
                        "Invoice %s marked overdue (due: %s)",
                        invoice.id,
                        invoice.due_date,
                    )

                elif invoice.due_date and invoice.due_date == reminder_date:
                    # Send reminder email (3 days before due)
                    from app.services.approval import send_payment_reminder_email

                    ed = invoice.extracted_data
                    amount_due = float(ed.amount_due) if ed and ed.amount_due else None

                    send_payment_reminder_email(
                        invoice_id=invoice.id,
                        vendor_name=ed.vendor_name if ed else None,
                        due_date=invoice.due_date.isoformat(),
                        amount_due=amount_due,
                        recipient_email=settings.payment_reminder_email,
                    )
                    log = ProcessingLog(
                        invoice_id=invoice.id,
                        step="payment_check",
                        status="reminder_sent",
                        message=f"Payment reminder sent for due date {invoice.due_date}",
                    )
                    session.add(log)
                    logger.info(
                        "Payment reminder sent for invoice %s (due: %s)",
                        invoice.id,
                        invoice.due_date,
                    )
            except Exception as exc:
                logger.warning(
                    "Payment check failed for invoice %s: %s",
                    invoice.id,
                    exc,
                )

        await session.commit()
