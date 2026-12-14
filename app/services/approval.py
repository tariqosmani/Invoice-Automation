"""Approval workflow service — token generation, email sending, token redemption."""

from __future__ import annotations

import logging
import smtplib
import uuid
from datetime import datetime, timedelta
from email.mime.text import MIMEText

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings

logger = logging.getLogger(__name__)

APPROVAL_TOKEN_EXPIRY_HOURS = 72  # Tokens expire after 3 days


async def create_approval_token(
    db: AsyncSession,
    invoice_id: uuid.UUID,
    approver_email: str | None = None,
) -> str:
    """Generate an approval token for the given invoice.

    Returns the raw token string (UUID hex).
    """
    from app.models.approval_token import ApprovalToken

    token = uuid.uuid4()
    token_str = token.hex

    expires_at = datetime.utcnow() + timedelta(hours=APPROVAL_TOKEN_EXPIRY_HOURS)

    at = ApprovalToken(
        invoice_id=invoice_id,
        token=token_str,
        approver_email=approver_email or settings.approval_from_email or "approver@example.com",
        expires_at=expires_at,
    )
    db.add(at)
    await db.flush()

    logger.info(
        "Approval token %s created for invoice %s (expires %s)",
        token_str[:8],
        invoice_id,
        expires_at.isoformat(),
    )
    return token_str


def send_approval_email(
    token: str,
    invoice_id: uuid.UUID,
    invoice_total: float | None,
    vendor_name: str | None,
    approver_email: str,
) -> None:
    """Send an approval request email with approve/reject links."""
    base_url = settings.approval_base_url or "http://localhost:8000"
    approve_url = f"{base_url}/api/v1/approvals/{token}/approve"
    reject_url = f"{base_url}/api/v1/approvals/{token}/reject"

    subject = f"Invoice Approval Required — {vendor_name or 'Unknown Vendor'}"
    total_str = f"${invoice_total:.2f}" if invoice_total is not None else "N/A"
    body = f"""An invoice requires your approval.

Invoice ID: {invoice_id}
Vendor: {vendor_name or "Unknown"}
Total: {total_str}

Please review and take action:

► Approve: {approve_url}
► Reject: {reject_url}

This link expires in {APPROVAL_TOKEN_EXPIRY_HOURS} hours.
"""

    _send_email(approver_email, subject, body, raise_on_error=True)


def send_payment_reminder_email(
    invoice_id: uuid.UUID,
    vendor_name: str | None,
    due_date: str,
    amount_due: float | None,
    recipient_email: str,
) -> None:
    """Send a payment reminder for an upcoming due date."""
    subject = "Payment Reminder — Invoice Due in 3 Days"
    amount_str = f"${amount_due:.2f}" if amount_due is not None else "N/A"
    body = f"""This is a payment reminder.

Invoice ID: {invoice_id}
Vendor: {vendor_name or "Unknown"}
Amount Due: {amount_str}
Due Date: {due_date}

Please process payment before the due date.
"""
    _send_email(recipient_email, subject, body)


def _send_email(to_email: str, subject: str, body: str, *, raise_on_error: bool = False) -> None:
    """Send an email via SMTP using configured settings."""
    if not settings.smtp_host:
        logger.warning("SMTP not configured — skipping email to %s: %s", to_email, subject)
        return

    try:
        msg = MIMEText(body, "plain", "utf-8")
        msg["Subject"] = subject
        msg["From"] = settings.approval_from_email or "noreply@invoiceprocessor.com"
        msg["To"] = to_email

        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30) as server:
            if settings.smtp_tls:
                server.starttls()
            if settings.smtp_user and settings.smtp_pass:
                server.login(settings.smtp_user, settings.smtp_pass)
            server.send_message(msg)

        logger.info("Email sent to %s: %s", to_email, subject)
    except Exception:
        logger.exception("Failed to send email to %s: %s", to_email, subject)
        if raise_on_error:
            raise


async def redeem_approval_token(
    db: AsyncSession,
    token_str: str,
    action: str,
) -> dict:
    """Redeem an approval token (approve or reject).

    Returns dict with invoice_id, action, and success status.
    """
    from app.models.approval_token import ApprovalToken
    from app.models.invoice import ApprovalStatus, Invoice, InvoiceStatus
    from app.models.processing_log import ProcessingLog
    from app.services.risk import open_flags

    result = await db.execute(select(ApprovalToken).where(ApprovalToken.token == token_str))
    token = result.scalar_one_or_none()

    if not token:
        return {"success": False, "error": "Invalid or expired approval token"}

    if token.used_at is not None:
        return {"success": False, "error": "Approval token has already been used"}

    if token.expires_at < datetime.utcnow().replace(tzinfo=token.expires_at.tzinfo):
        return {"success": False, "error": "Approval token has expired"}

    if action == "approved" and await open_flags(db, token.invoice_id):
        return {"success": False, "error": "This invoice has open risk flags"}

    invoice = await db.get(Invoice, token.invoice_id)
    if action == "approved" and invoice and invoice.status != InvoiceStatus.done:
        return {"success": False, "error": "Review the invoice before approving it"}

    # A conditional write prevents simultaneous submissions from both redeeming the token.
    consumed = await db.scalar(
        update(ApprovalToken)
        .where(ApprovalToken.id == token.id, ApprovalToken.used_at.is_(None))
        .values(used_at=datetime.utcnow(), action=action)
        .returning(ApprovalToken.id)
    )
    if consumed is None:
        return {"success": False, "error": "Approval token has already been used"}

    # Update invoice approval_status
    if invoice:
        if action == "approved":
            invoice.approval_status = ApprovalStatus.approved
        elif action == "rejected":
            invoice.approval_status = ApprovalStatus.rejected

        # Append to processing log
        log = ProcessingLog(
            invoice_id=invoice.id,
            step="approval",
            status=action,
            message=f"Invoice {action} via approval token",
        )
        db.add(log)
        await db.flush()

    return {
        "success": True,
        "action": action,
        "invoice_id": str(token.invoice_id),
    }


async def send_approval_webhook(invoice_id: str, action: str) -> None:
    """Notify the configured webhook after an approval decision is committed."""
    try:
        from app.database import async_session_factory
        from app.models.invoice import Invoice
        from app.models.organization import DEFAULT_ORGANIZATION_ID, Organization
        from app.services.webhook_delivery import send_webhook

        async with async_session_factory() as session:
            invoice = await session.get(Invoice, uuid.UUID(invoice_id))
            if not invoice:
                return
            org = await session.get(
                Organization, invoice.organization_id or DEFAULT_ORGANIZATION_ID
            )
            if not org or not org.webhook_url:
                return
            webhook_url = org.webhook_url
            secret = (org.settings or {}).get("webhook_secret")

        payload = {
            "event": f"invoice.{action}",
            "invoice_id": invoice_id,
            "approval_status": action,
            "timestamp": datetime.utcnow().isoformat(),
        }

        await send_webhook(webhook_url, payload, secret)
    except Exception as exc:
        logger.warning("Approval webhook delivery failed: %s", exc)
