"""Operations numbers and AI token records. Formulas: docs/DASHBOARD.md."""

from __future__ import annotations

import logging
import uuid
from collections import Counter, defaultdict
from contextlib import asynccontextmanager
from typing import Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.llm_client import usage_log
from app.models.ai_usage import AIUsage
from app.models.goods_receipt import ReceiptMatch
from app.models.invoice import ApprovalStatus, Invoice, InvoiceStatus, POMatchStatus
from app.models.processing_log import ProcessingLog
from app.models.risk import RiskFlag

logger = logging.getLogger(__name__)

FINISHED = (InvoiceStatus.done, InvoiceStatus.needs_review, InvoiceStatus.failed)
APPROVED = (ApprovalStatus.approved, ApprovalStatus.auto_approved)


@asynccontextmanager
async def record_ai_usage(session: AsyncSession, invoice_id: uuid.UUID | str):
    """Store the tokens of every model reply made inside this block."""
    invoice_id = uuid.UUID(str(invoice_id))
    # An invoice read before tokens were recorded must stay "unknown", not show only this run.
    ran_before = await session.scalar(
        select(ProcessingLog.id)
        .where(ProcessingLog.invoice_id == invoice_id, ProcessingLog.step == "extraction")
        .limit(1)
    )
    recorded = await session.scalar(
        select(AIUsage.id).where(AIUsage.invoice_id == invoice_id).limit(1)
    )
    unrecorded = [(None, None)] if ran_before and not recorded else []
    calls: list = []
    token = usage_log.set(calls)
    try:
        yield
    finally:
        usage_log.reset(token)
        try:
            for input_tokens, output_tokens in unrecorded + calls:
                session.add(
                    AIUsage(
                        invoice_id=invoice_id,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                    )
                )
            await session.commit()
        except Exception:
            await session.rollback()
            logger.exception("Could not store AI usage for invoice %s", invoice_id)


def usage_totals(rows: Iterable) -> dict | None:
    """Tokens and cost of one invoice. None if any reply is unknown, or there is none."""
    rows = list(rows)
    if not rows or any(r.input_tokens is None or r.output_tokens is None for r in rows):
        return None
    input_tokens = sum(r.input_tokens for r in rows)
    output_tokens = sum(r.output_tokens for r in rows)
    prices = (settings.ai_input_price_per_million, settings.ai_output_price_per_million)
    cost = None
    if None not in prices:
        cost = (input_tokens * prices[0] + output_tokens * prices[1]) / 1_000_000
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "estimated_cost_usd": cost,
    }


def _ratio(part: float, whole: int) -> float | None:
    return part / whole if whole else None


async def operations_stats(db: AsyncSession) -> dict:
    # ponytail: counts in Python so SQLite and PostgreSQL agree; move into SQL past ~10k invoices.
    invoices = (
        await db.execute(
            select(
                Invoice.id,
                Invoice.status,
                Invoice.approval_status,
                Invoice.po_match_status,
                Invoice.created_at,
                ReceiptMatch.status.label("receipt_status"),
            )
            .outerjoin(ReceiptMatch, ReceiptMatch.invoice_id == Invoice.id)
            .where(Invoice.status.in_(FINISHED))
        )
    ).all()

    flagged: set[uuid.UUID] = set()
    open_codes: defaultdict[uuid.UUID, set[str]] = defaultdict(set)
    for flag in await db.execute(select(RiskFlag.invoice_id, RiskFlag.code, RiskFlag.cleared_at)):
        flagged.add(flag.invoice_id)
        if flag.cleared_at is None:
            open_codes[flag.invoice_id].add(flag.code)

    # When each step last happened, per invoice.
    times: defaultdict[uuid.UUID, dict] = defaultdict(dict)
    log_rows = await db.execute(
        select(
            ProcessingLog.invoice_id,
            ProcessingLog.step,
            ProcessingLog.status,
            ProcessingLog.created_at,
        )
        .where(ProcessingLog.step.in_(["approval", "review", "reprocess"]))
        .order_by(ProcessingLog.created_at)
    )
    for log in log_rows:
        times[log.invoice_id][(log.step, log.status)] = log.created_at

    usage: defaultdict[uuid.UUID, list] = defaultdict(list)
    for row in await db.execute(
        select(AIUsage.invoice_id, AIUsage.input_tokens, AIUsage.output_tokens)
    ):
        usage[row.invoice_id].append(row)

    touchless = exceptions = held = 0
    reasons: Counter[str] = Counter()
    receipt_counts: Counter[str] = Counter()
    hours: list[float] = []
    totals: list[dict] = []
    for invoice in invoices:
        steps = times.get(invoice.id, {})
        done = invoice.status == InvoiceStatus.done
        if invoice.receipt_status:
            receipt_counts[invoice.receipt_status] += 1
        reviewed = ("review", "success") in steps
        problem = not done or reviewed or invoice.id in flagged
        exceptions += problem
        touchless += (
            not problem
            and invoice.approval_status == ApprovalStatus.auto_approved
            and ("reprocess", "started") not in steps
        )

        if not done:
            held += 1
            why = set(open_codes.get(invoice.id, ()))
            if invoice.status == InvoiceStatus.failed:
                why.add("processing_failed")
            if invoice.receipt_status in ("awaiting_receipt", "mismatch"):
                why.add(f"receipt_{invoice.receipt_status}")
            elif invoice.po_match_status == POMatchStatus.discrepancy:
                why.add("po_mismatch")
            reasons.update(why or {"checks_or_low_confidence"})

        approved_at = steps.get(("approval", invoice.approval_status.value))
        if done and invoice.approval_status in APPROVED and approved_at:
            # An automatic approval given before a review only counts once the review is done.
            end = max(approved_at, steps.get(("review", "success"), approved_at))
            hours.append((end - invoice.created_at).total_seconds() / 3600)

        if total := usage_totals(usage.get(invoice.id, ())):
            totals.append(total)

    costs = [t["estimated_cost_usd"] for t in totals if t["estimated_cost_usd"] is not None]
    return {
        "finished": len(invoices),
        "touchless_rate": _ratio(touchless, len(invoices)),
        "exception_rate": _ratio(exceptions, len(invoices)),
        "held": held,
        "hold_reasons": [{"reason": r, "count": n} for r, n in reasons.most_common()],
        "receipt_match_counts": dict(receipt_counts),
        "avg_hours_to_approval": _ratio(sum(hours), len(hours)),
        "approval_count": len(hours),
        "usage_known": len(totals),
        "usage_unknown": len(invoices) - len(totals),
        "avg_tokens": _ratio(
            sum(t["input_tokens"] + t["output_tokens"] for t in totals), len(totals)
        ),
        "avg_cost_usd": _ratio(sum(costs), len(costs)),
    }
