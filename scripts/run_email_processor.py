#!/usr/bin/env python3
"""Standalone Gmail invoice processor — polls inbox, processes invoices inline.

No Celery/Redis needed. Run directly:
    python scripts/run_email_processor.py   (from the project root)

Reads invoice attachments from Gmail via IMAP and runs the shared pipeline.
"""

from __future__ import annotations

import asyncio
import email
import imaplib
import logging
import os
import sys
import time
from typing import Optional

# Ensure the app package is importable
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import settings
from app.database import async_session_factory, init_db
from app.models.invoice import InvoiceSource
from app.models.processing_log import ProcessingLog
from app.services.email_monitor import decode_mime_header, is_invoice_attachment
from app.services.ingestion import IngestionError, create_invoice_record
from app.workers.invoice_worker import dispatch_invoice

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("email_processor")

# ─── Gmail IMAP Config ──────────────────────────────────────────────

IMAP_HOST = settings.email_host or "imap.gmail.com"
IMAP_PORT = settings.email_port or 993
IMAP_USERNAME = settings.email_username or ""
IMAP_PASSWORD = settings.email_password or ""
CHECK_INTERVAL_SECONDS = settings.email_check_interval or 300  # Check every 5 minutes


async def create_and_process_attachment(
    attachment_data: bytes, filename: str, sender: str, subject: str
) -> Optional[str]:
    """Store an attachment and run it through the shared pipeline."""
    async with async_session_factory() as session:
        try:
            invoice = await create_invoice_record(
                db=session,
                filename=filename,
                content=attachment_data,
                source=InvoiceSource.email,
            )
        except IngestionError as exc:
            logger.warning("Skipping invalid attachment %s: %s", filename, exc)
            return None
        invoice_id = str(invoice.id)
        session.add(
            ProcessingLog(
                invoice_id=invoice.id,
                step="ingestion",
                status="success",
                message=f"From: {sender}, Subject: {subject}",
            )
        )
        await session.commit()

    await dispatch_invoice(invoice_id)
    return invoice_id


# ─── Email Check ────────────────────────────────────────────────────


async def check_and_process_emails() -> int:
    """Check Gmail inbox for unseen invoice emails. Returns count processed."""
    processed = 0

    try:
        mail = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT)
        mail.login(IMAP_USERNAME, IMAP_PASSWORD)
        mail.select("INBOX")

        status, messages = mail.search(None, "UNSEEN")
        if status != "OK":
            mail.close()
            mail.logout()
            return 0

        email_ids = messages[0].split() if messages[0] else []
        logger.info("Found %d unseen email(s)", len(email_ids))

        for eid in email_ids:
            try:
                status, msg_data = mail.fetch(eid, "(RFC822)")
                if status != "OK":
                    continue

                raw_email = msg_data[0][1]
                msg = email.message_from_bytes(raw_email)

                subject = decode_mime_header(msg.get("Subject", ""))
                sender = decode_mime_header(msg.get("From", ""))

                logger.info("Processing email: %s from %s", subject, sender)

                # Extract attachments
                for part in msg.walk():
                    ext = is_invoice_attachment(part)
                    if not ext:
                        continue

                    filename = part.get_filename()
                    if not filename:
                        filename = f"invoice_{eid.decode()}.{ext}"
                    filename = decode_mime_header(filename)

                    attachment_data = part.get_payload(decode=True)
                    if not attachment_data:
                        continue

                    invoice_id = await create_and_process_attachment(
                        attachment_data,
                        filename,
                        sender,
                        subject,
                    )
                    if invoice_id:
                        processed += 1

            except Exception as exc:
                logger.exception("Failed to process email %s: %s", eid, exc)

        mail.close()
        mail.logout()

    except Exception as exc:
        logger.exception("Email check failed: %s", exc)

    return processed


# ─── Main Loop ──────────────────────────────────────────────────────


async def main() -> None:
    """Initialize DB and start the email monitoring loop."""
    settings.run_pipeline_inline = True
    logger.info("=" * 60)
    logger.info("Invoice Email Processor Starting")
    logger.info("IMAP: %s:%d as %s", IMAP_HOST, IMAP_PORT, IMAP_USERNAME)
    logger.info("DB: %s", settings.database_url)
    logger.info("Storage: %s", settings.storage_backend)
    logger.info("LLM: %s (%s)", settings.llm_provider, settings.custom_model)
    logger.info("Airtable sync: %s", settings.airtable_sync_enabled)
    logger.info("Check interval: %ds", CHECK_INTERVAL_SECONDS)
    logger.info("=" * 60)

    # Initialize database tables
    await init_db()
    logger.info("Database initialized")

    while True:
        try:
            logger.info("Checking inbox...")
            start = time.time()
            count = await check_and_process_emails()
            elapsed = time.time() - start

            if count:
                logger.info("Processed %d invoice(s) in %.1fs", count, elapsed)
            else:
                logger.debug("No invoices found (%.1fs)", elapsed)

        except KeyboardInterrupt:
            logger.info("Shutting down...")
            break
        except Exception as exc:
            logger.exception("Unexpected error in main loop: %s", exc)

        await asyncio.sleep(CHECK_INTERVAL_SECONDS)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Stopped")
