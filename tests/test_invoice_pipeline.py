"""Exercise the worker from a saved invoice through its database results."""

from datetime import date
from io import BytesIO
from unittest.mock import Mock

import pytest_asyncio
from PIL import Image
from sqlalchemy import select

from app.config import settings
from app.core.llm_client import llm_client
from app.core.storage import storage
from app.database import async_session_factory
from app.models.invoice import ApprovalStatus, Invoice, InvoiceStatus
from app.models.line_item import LineItem
from app.models.processing_log import ProcessingLog
from app.services import vendor_matching
from app.workers import invoice_worker


@pytest_asyncio.fixture
async def pipeline_invoice(monkeypatch):
    model = Mock(
        return_value={
            "invoice_number": "TEST-001",
            "vendor_name": "Test Supplier",
            "issue_date": "2026-01-10",
            "currency": "USD",
            "payment_terms": "Net 30",
            "subtotal": 100,
            "grand_total": 100,
            "line_items": [{"description": "Test service", "net_amount": 100}],
        }
    )
    monkeypatch.setattr(llm_client, "extract", model)
    monkeypatch.setattr(invoice_worker.deliver_webhook_task, "delay", Mock())
    monkeypatch.setattr(settings, "approval_threshold", 200)

    image = BytesIO()
    Image.new("RGB", (16, 16), "white").save(image, format="PNG")
    content = image.getvalue()
    file_path = storage.save("pipeline/test-invoice.png", content)
    async with async_session_factory() as session:
        invoice = Invoice(
            file_path=file_path,
            original_filename="test-invoice.png",
            file_type="png",
            file_size=len(content),
        )
        session.add(invoice)
        await session.commit()
        return invoice.id, content, model


async def test_pipeline_persists_invoice_results(pipeline_invoice):
    invoice_id, content, model = pipeline_invoice
    result = await invoice_worker._run_pipeline(str(invoice_id))
    model.assert_called_once_with([content])
    assert result["status"] == "done", result

    async with async_session_factory() as session:
        saved = await session.get(Invoice, invoice_id)
        assert (saved.status, saved.due_date, saved.approval_status) == (
            InvoiceStatus.done,
            date(2026, 2, 9),
            ApprovalStatus.auto_approved,
        )
        assert saved.confidence_score == result["confidence"]


async def _flush_invalid_line_item(session):
    session.add(LineItem(invoice_id=None, line_number=1))
    await session.flush()


async def test_pipeline_persists_failure_after_save_error(pipeline_invoice, monkeypatch):
    invoice_id, _, _ = pipeline_invoice

    async def fail_save(session, *_args):
        await _flush_invalid_line_item(session)

    monkeypatch.setattr(invoice_worker, "_save_extraction_results", fail_save)
    result = await invoice_worker._run_pipeline(str(invoice_id))

    assert result["status"] == "failed"
    (error,) = result["errors"]
    assert "line_items.invoice_id" in error
    async with async_session_factory() as session:
        saved = await session.get(Invoice, invoice_id)
        assert saved.status == InvoiceStatus.failed
        assert saved.error_message == error
        assert saved.needs_review
        logs = await session.scalars(
            select(ProcessingLog).where(
                ProcessingLog.invoice_id == invoice_id, ProcessingLog.status == "failed"
            )
        )
        assert {log.step: log.message for log in logs} == {"save": error, "pipeline": error}


async def test_pipeline_finishes_after_vendor_matching_write_error(pipeline_invoice, monkeypatch):
    invoice_id, _, _ = pipeline_invoice

    async def fail_vendor_match(_invoice_id, session):
        await _flush_invalid_line_item(session)

    monkeypatch.setattr(vendor_matching, "match_vendor", fail_vendor_match)
    result = await invoice_worker._run_pipeline(str(invoice_id))

    assert result["status"] == "done", result
    async with async_session_factory() as session:
        saved = await session.get(Invoice, invoice_id)
        assert saved.status == InvoiceStatus.done
        assert saved.due_date == date(2026, 2, 9)
        assert saved.approval_status == ApprovalStatus.auto_approved
        log = await session.scalar(
            select(ProcessingLog).where(
                ProcessingLog.invoice_id == invoice_id,
                ProcessingLog.step == "vendor_matching",
                ProcessingLog.status == "failed",
            )
        )
        assert "line_items.invoice_id" in log.message
