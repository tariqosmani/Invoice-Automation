"""Email monitoring service — watches IMAP inbox for invoice attachments."""

from __future__ import annotations

import email
import hashlib
import imaplib
import logging
from email.header import decode_header
from pathlib import PurePath
from typing import Optional

from sqlalchemy import select

from app.config import settings
from app.models.invoice import InvoiceSource, InvoiceStatus
from app.models.processing_log import ProcessingLog

logger = logging.getLogger(__name__)


def decode_mime_header(header_value: str) -> str:
    """Decode a MIME encoded header value."""
    if not header_value:
        return ""
    decoded_parts = decode_header(header_value)
    parts = []
    for part, charset in decoded_parts:
        if isinstance(part, bytes):
            charset = charset or "utf-8"
            try:
                parts.append(part.decode(charset))
            except (LookupError, UnicodeDecodeError):
                parts.append(part.decode("utf-8", errors="replace"))
        else:
            parts.append(part)
    return " ".join(parts)


ALLOWED_ATTACHMENT_TYPES = {
    "application/pdf": "pdf",
    "application/xml": "xml",
    "text/xml": "xml",
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/tiff": "tiff",
}


def is_invoice_attachment(part) -> Optional[str]:
    """Check if an email part is an invoice attachment. Returns extension or None."""
    content_type = part.get_content_type()
    if part.get_content_disposition() != "attachment":
        return None
    if content_type == "application/octet-stream":
        if PurePath(part.get_filename() or "").suffix.lower() == ".xml":
            return "xml"
        return None
    return ALLOWED_ATTACHMENT_TYPES.get(content_type)


async def check_email_inbox() -> int:
    """Check configured IMAP inbox and process invoice attachments.

    Returns number of invoices processed.
    """
    if not settings.email_host or not settings.email_username:
        logger.info("Email monitoring not configured — skipping")
        return 0

    processed = 0

    try:
        with imaplib.IMAP4_SSL(settings.email_host, settings.email_port) as mail:
            mail.login(settings.email_username, settings.email_password or "")
            status, _ = mail.select("INBOX")
            if status != "OK":
                return 0
            status, messages = mail.uid("SEARCH", None, "UNSEEN")
            if status != "OK" or not messages or not messages[0]:
                return 0

            for uid in messages[0].split():
                try:
                    status, parts = mail.uid("FETCH", uid, "(BODY.PEEK[])")
                    if status != "OK":
                        continue
                    message = next(
                        (
                            part[1]
                            for part in parts
                            if isinstance(part, tuple) and isinstance(part[1], bytes)
                        ),
                        None,
                    )
                    if message is None:
                        continue
                    processed += await _process_email_attachments(message, uid)
                    status, _ = mail.uid("STORE", uid, "+FLAGS.SILENT", r"(\Seen)")
                    if status != "OK":
                        logger.warning("Could not mark email UID %s as read", uid)
                except Exception:
                    logger.exception("Failed to process email UID %s", uid)
    except Exception:
        logger.exception("Email monitoring failed")

    return processed


async def _process_email_attachments(message: bytes, uid: bytes) -> int:
    from app.database import async_session_factory
    from app.services.ingestion import create_invoice_record
    from app.workers.invoice_worker import dispatch_invoice

    message_hash = hashlib.sha256(message).hexdigest()
    parsed = email.message_from_bytes(message)
    processed = 0

    for index, part in enumerate(parsed.walk()):
        extension = is_invoice_attachment(part)
        if not extension:
            continue
        filename = decode_mime_header(part.get_filename() or f"invoice_{uid.decode()}.{extension}")
        content = part.get_payload(decode=True)
        if not content:
            raise ValueError(f"Empty invoice attachment: {filename}")

        async with async_session_factory() as session:
            invoice = await create_invoice_record(
                db=session,
                filename=filename,
                content=content,
                source=InvoiceSource.email,
                attachment_key=f"{message_hash}_{index}",
            )
            invoice_id = invoice.id
            dispatched = await session.scalar(
                select(ProcessingLog.id)
                .where(
                    ProcessingLog.invoice_id == invoice_id,
                    ProcessingLog.step == "email_dispatch",
                    ProcessingLog.status == "success",
                )
                .limit(1)
            )
            await session.commit()
        if dispatched is not None:
            continue

        result = await dispatch_invoice(str(invoice_id))
        if result is not None and result["status"] == InvoiceStatus.failed:
            raise RuntimeError(f"Processing failed for invoice {invoice_id}")

        async with async_session_factory() as session:
            session.add(
                ProcessingLog(
                    invoice_id=invoice_id,
                    step="email_dispatch",
                    status="success",
                    message="Email attachment dispatched",
                )
            )
            await session.commit()
        processed += 1

    return processed
