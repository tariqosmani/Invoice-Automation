"""Suggest account codes from human-coded lines on earlier invoices."""

from collections import Counter, defaultdict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.invoice import ApprovalStatus, Invoice, InvoiceStatus
from app.models.line_item import LineItem
from app.models.risk import RiskFlag
from app.schemas import AccountSuggestion


def _normalize(value: str | None) -> str:
    return " ".join((value or "").casefold().split())


async def suggest_accounts(db: AsyncSession, invoice: Invoice) -> dict:
    if not invoice.vendor_id or not invoice.line_items:
        return {}
    open_risk = select(RiskFlag.id).where(
        RiskFlag.invoice_id == Invoice.id, RiskFlag.cleared_at.is_(None)
    )
    history = await db.execute(
        select(LineItem.item_code, LineItem.description, LineItem.account_code)
        .join(Invoice, Invoice.id == LineItem.invoice_id)
        .where(
            Invoice.vendor_id == invoice.vendor_id,
            Invoice.organization_id == invoice.organization_id,
            Invoice.created_at < invoice.created_at,
            Invoice.status == InvoiceStatus.done,
            Invoice.approval_status != ApprovalStatus.rejected,
            LineItem.account_code.is_not(None),
            ~open_risk.exists(),
        )
    )
    by_item = defaultdict(Counter)
    by_description = defaultdict(Counter)
    for item_code, description, account in history:
        if key := _normalize(item_code):
            by_item[key][account] += 1
        if key := _normalize(description):
            by_description[key][account] += 1

    suggestions = {}
    for line in invoice.line_items:
        votes = by_item.get(_normalize(line.item_code)) or by_description.get(
            _normalize(line.description)
        )
        if not votes:
            continue
        account, count = votes.most_common(1)[0]
        total = votes.total()
        if count * 2 > total:
            suggestions[line.id] = AccountSuggestion(
                account_code=account, confidence=count / total, matching_lines=total
            )
    return suggestions
