"""Risk checks. Any open flag holds the invoice until a named person clears it."""

from __future__ import annotations

import logging
import re
import unicodedata
import uuid
from datetime import datetime
from decimal import Decimal
from pathlib import PurePosixPath
from statistics import median

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.approval_token import ApprovalToken
from app.models.extracted_data import ExtractedData
from app.models.goods_receipt import ReceiptMatch
from app.models.invoice import ApprovalStatus, Invoice, InvoiceStatus
from app.models.processing_log import ProcessingLog
from app.models.risk import RiskFlag, VendorBankDetails

logger = logging.getLogger(__name__)

NEAR_DAYS = 7  # monthly bills are further apart than this
UNUSUAL_FACTOR = 3  # times the vendor's middle (median) total
MIN_HISTORY = 3  # earlier finished invoices needed before "usual" means anything
DUPLICATE_CODES = {"same_file", "same_number", "similar_invoice"}
LEGAL_SUFFIXES = {"ab", "ag", "bv", "co", "corp", "gmbh", "inc", "llc", "ltd", "limited", "sa"}


def _words(text: str | None) -> list[str]:
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text or "").casefold())


def normalise_vendor(name: str | None) -> str:
    words = _words(name)
    while len(words) > 1 and words[-1] in LEGAL_SUFFIXES:
        words.pop()
    return "".join(words)


def normalise_number(number: str | None) -> str:
    """ "INV-0042", "inv 42" and "INV42" are the same invoice number."""
    return re.sub(r"(?<!\d)0+(?=\d)", "", "".join(_words(number)))


def _bank(value: str | None) -> str:
    return "".join(_words(value))


async def open_flags(db: AsyncSession, invoice_id: uuid.UUID) -> list[RiskFlag]:
    result = await db.scalars(
        select(RiskFlag)
        .where(RiskFlag.invoice_id == invoice_id, RiskFlag.cleared_at.is_(None))
        .order_by(RiskFlag.created_at, RiskFlag.code)
    )
    return list(result)


async def run_risk_checks(db: AsyncSession, invoice_id: uuid.UUID) -> list[RiskFlag]:
    """Add any new findings and hold the invoice if a flag is open. Returns the open flags.

    Never removes or clears a flag. The caller commits.
    """
    invoice = (
        await db.scalars(
            select(Invoice)
            .where(Invoice.id == invoice_id)
            .options(selectinload(Invoice.extracted_data), selectinload(Invoice.line_items))
        )
    ).one()
    known = {
        (flag.code, flag.key)
        for flag in await db.scalars(select(RiskFlag).where(RiskFlag.invoice_id == invoice_id))
    }

    for code, key, reason in await _findings(db, invoice):
        key = key[:255]
        if (code, key) in known:
            continue
        known.add((code, key))
        db.add(RiskFlag(invoice_id=invoice_id, code=code, key=key, reason=reason))
        db.add(ProcessingLog(invoice_id=invoice_id, step="risk", status="flagged", message=reason))
    await db.flush()

    flags = await open_flags(db, invoice_id)
    receipt_match = await db.get(ReceiptMatch, invoice_id)
    if flags or (receipt_match and receipt_match.status != "matched"):
        await _hold(db, invoice, flags)
    return flags


async def _hold(db: AsyncSession, invoice: Invoice, flags: list[RiskFlag]) -> None:
    invoice.status = InvoiceStatus.needs_review
    invoice.needs_review = True
    invoice.is_duplicate = any(flag.code in DUPLICATE_CODES for flag in flags)
    # An earlier approval does not cover a new finding. A rejection stands.
    if invoice.approval_status != ApprovalStatus.rejected:
        invoice.approval_status = ApprovalStatus.pending_approval
    await db.execute(
        update(ApprovalToken)
        .where(ApprovalToken.invoice_id == invoice.id, ApprovalToken.used_at.is_(None))
        .values(used_at=datetime.utcnow(), action="held")
    )
    await db.flush()


async def _findings(db: AsyncSession, invoice: Invoice) -> list[tuple[str, str, str]]:
    found: list[tuple[str, str, str]] = []

    def label(other: Invoice) -> str:
        return f"{other.original_filename} ({str(other.id)[:8]})"

    # Stored files are named <id>_<content hash>.<ext> (see ingestion).
    content_hash = PurePosixPath(invoice.file_path).stem.rpartition("_")[2]
    if re.fullmatch(r"[0-9a-f]{16}", content_hash):
        same_files = await db.scalars(
            select(Invoice).where(
                Invoice.id != invoice.id, Invoice.file_path.contains(f"_{content_hash}.")
            )
        )
        for other in same_files:
            found.append(("same_file", str(other.id), f"Exactly the same file as {label(other)}"))

    ed = invoice.extracted_data
    if ed is None:
        return found

    vendor = normalise_vendor(ed.vendor_name)
    number = normalise_number(ed.invoice_number)
    total = ed.grand_total
    # ponytail: compares against every earlier invoice; add normalised columns past ~10k.
    rows = await db.execute(
        select(Invoice, ExtractedData)
        .join(ExtractedData, ExtractedData.invoice_id == Invoice.id)
        .where(Invoice.id != invoice.id)
    )
    history: list[Decimal] = []
    for other, data in rows:
        same_vendor = (invoice.vendor_id is not None and invoice.vendor_id == other.vendor_id) or (
            vendor != "" and vendor == normalise_vendor(data.vendor_name)
        )
        if not same_vendor:
            continue
        same_currency = data.currency == ed.currency
        if (
            same_currency
            and data.grand_total is not None
            and data.grand_total > 0
            and other.status == InvoiceStatus.done
            and other.approval_status != ApprovalStatus.rejected
        ):
            history.append(data.grand_total)
        if number and number == normalise_number(data.invoice_number):
            found.append(
                (
                    "same_number",
                    str(other.id),
                    f"Same vendor and invoice number ({data.invoice_number}) as {label(other)}",
                )
            )
        elif (
            same_currency
            and total is not None
            and total == data.grand_total
            and ed.issue_date
            and data.issue_date
            and abs((ed.issue_date - data.issue_date).days) <= NEAR_DAYS
        ):
            found.append(
                (
                    "similar_invoice",
                    str(other.id),
                    f"Same vendor and amount ({total}) within {NEAR_DAYS} days of "
                    f"{label(other)}, dated {data.issue_date}",
                )
            )

    if total is not None and len(history) >= MIN_HISTORY:
        usual = median(history)
        if total > usual * UNUSUAL_FACTOR:
            found.append(
                (
                    "unusual_amount",
                    f"{total} {ed.currency}",
                    f"Total {total} is more than {UNUSUAL_FACTOR} times this vendor's "
                    f"usual {usual}",
                )
            )

    found += await _bank_findings(db, invoice, ed)
    found += _total_findings(invoice, ed)
    return found


async def _bank_findings(
    db: AsyncSession, invoice: Invoice, ed: ExtractedData
) -> list[tuple[str, str, str]]:
    record = invoice.vendor_id and await db.get(VendorBankDetails, invoice.vendor_id)
    if not record:
        return []
    pairs = [
        ("IBAN", _bank(ed.vendor_bank_iban), _bank(record.iban)),
        ("account number", _bank(ed.vendor_bank_account), _bank(record.account)),
        ("SWIFT", _bank(ed.vendor_bank_swift)[:8], _bank(record.swift)[:8]),
    ]
    printed = [label for label, new, _ in pairs if new]
    if not printed or not any(old for _, _, old in pairs):
        return []
    different = [label for label, new, old in pairs if new and old and new != old]
    # Payment details of a kind we have never recorded cannot be confirmed either.
    comparable = any(new and old for label, new, old in pairs if label != "SWIFT")
    paying_to = any(new for label, new, _ in pairs if label != "SWIFT")
    if not different and (comparable or not paying_to):
        return []
    return [
        (
            "bank_changed",
            "|".join(new for _, new, _ in pairs),
            f"Bank details differ from the vendor record ({', '.join(different or printed)}). "
            "Confirm them with the vendor before paying",
        )
    ]


def _total_findings(invoice: Invoice, ed: ExtractedData) -> list[tuple[str, str, str]]:
    problems = []
    if ed.grand_total is not None and ed.subtotal is not None:
        expected = ed.subtotal + (ed.tax_total or 0) - (ed.discount_total or 0)
        if abs(ed.grand_total - expected) > Decimal("0.05"):
            problems.append(
                f"subtotal, tax and discount give {expected}, but the total is {ed.grand_total}"
            )
    nets = [line.net_amount for line in invoice.line_items]
    if ed.subtotal is not None and nets and None not in nets:
        if abs(sum(nets) - ed.subtotal) > Decimal("1.00"):
            problems.append(f"the lines add up to {sum(nets)}, but the subtotal is {ed.subtotal}")
    if not problems:
        return []
    reason = "Totals do not add up: " + "; ".join(problems)
    return [("totals", reason, reason)]
