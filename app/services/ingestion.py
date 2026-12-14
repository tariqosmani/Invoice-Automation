"""Ingestion service — file validation, dedup, and queue routing."""

from __future__ import annotations

import hashlib
import uuid
from typing import Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.storage import storage
from app.models.invoice import Invoice, InvoiceSource, InvoiceStatus
from app.models.organization import DEFAULT_ORGANIZATION_ID, Organization


class IngestionError(Exception):
    """Raised when an invoice file cannot be ingested."""


async def ensure_default_organization(db: AsyncSession) -> Organization:
    organization = await db.get(Organization, DEFAULT_ORGANIZATION_ID)
    if organization is None:
        try:
            async with db.begin_nested():
                organization = Organization(id=DEFAULT_ORGANIZATION_ID, name="Default Organization")
                db.add(organization)
                await db.flush()
        except IntegrityError:
            organization = await db.get(Organization, DEFAULT_ORGANIZATION_ID)
            if organization is None:
                raise
    return organization


def validate_file(filename: str, content: bytes) -> str:
    """Validate file type and size. Returns the file extension."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""

    if ext not in settings.allowed_extensions_list:
        raise IngestionError(
            (
                f"File type '.{ext}' not allowed. "
                f"Allowed: {', '.join(settings.allowed_extensions_list)}"
            )
        )

    if len(content) > settings.max_file_size_bytes:
        raise IngestionError(
            f"File too large ({len(content)} bytes). Max: {settings.max_file_size_mb} MB"
        )

    return ext


async def check_duplicate(
    db: AsyncSession, content: bytes, vendor_name: Optional[str] = None
) -> bool:
    """Check if an invoice with the same content hash already exists."""
    content_hash = hashlib.sha256(content).hexdigest()

    # Simple check: same hash in filename (we store hash in metadata)
    # More advanced: check invoice_number + vendor_name after extraction
    result = await db.execute(select(Invoice).where(Invoice.file_path.contains(content_hash[:16])))
    return result.scalar_one_or_none() is not None


async def create_invoice_record(
    db: AsyncSession,
    filename: str,
    content: bytes,
    source: InvoiceSource = InvoiceSource.upload,
    organization_id: Optional[uuid.UUID] = None,
    *,
    attachment_key: str | None = None,
) -> Invoice:
    """Validate, store, and create a database record for an invoice."""
    # Validate
    ext = validate_file(filename, content)
    if organization_id is None:
        organization_id = (await ensure_default_organization(db)).id

    # Generate storage path
    file_id = attachment_key or uuid.uuid4().hex[:12]
    content_hash = hashlib.sha256(content).hexdigest()[:16]
    storage_path = f"invoices/{file_id}_{content_hash}.{ext}"
    if attachment_key:
        previous = await db.scalar(select(Invoice).where(Invoice.file_path == storage_path))
        if previous is not None:
            return previous

    # Store file
    storage.save(storage_path, content)

    # Create database record
    invoice = Invoice(
        organization_id=organization_id,
        status=InvoiceStatus.pending,
        source=source,
        file_path=storage_path,
        original_filename=filename,
        file_type=ext,
        file_size=len(content),
    )

    db.add(invoice)
    await db.flush()
    return invoice
