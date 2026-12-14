"""Exercise the worker from a saved invoice through its database results."""

from datetime import date
from io import BytesIO
from unittest.mock import Mock

import pytest
from PIL import Image

from app.config import settings
from app.core.llm_client import llm_client
from app.core.storage import storage
from app.database import async_session_factory
from app.models.invoice import ApprovalStatus, Invoice, InvoiceStatus
from app.workers import invoice_worker


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="Task 1: the worker detaches the invoice before saving its results",
)
async def test_pipeline_persists_invoice_results(monkeypatch):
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
        invoice_id = invoice.id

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
