"""Exercise the worker from a saved invoice through its database results."""

from datetime import date, datetime, timezone
from io import BytesIO
from unittest.mock import AsyncMock, Mock

import pytest_asyncio
from PIL import Image
from sqlalchemy import select

from app.config import settings
from app.core.llm_client import llm_client
from app.core.storage import storage
from app.database import async_session_factory
from app.models.approval_token import ApprovalToken
from app.models.invoice import ApprovalStatus, Invoice, InvoiceStatus
from app.models.line_item import LineItem
from app.models.organization import Organization
from app.models.po_match import POMatch
from app.models.processing_log import ProcessingLog
from app.models.purchase_order import PurchaseOrder
from app.models.xero_credential import XeroCredential
from app.services import airtable_sync, approval, vendor_matching, xero_sync
from app.services.extractor import EXTRACTION_SCHEMA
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
    model.assert_called_once_with([content], schema=EXTRACTION_SCHEMA)
    assert result["status"] == "done", result

    async with async_session_factory() as session:
        saved = await session.get(Invoice, invoice_id)
        assert (saved.status, saved.due_date, saved.approval_status) == (
            InvoiceStatus.done,
            date(2026, 2, 9),
            ApprovalStatus.auto_approved,
        )
        assert saved.confidence_score == result["confidence"]


async def test_pipeline_syncs_final_status_to_airtable(pipeline_invoice, monkeypatch):
    invoice_id, _, _ = pipeline_invoice
    sync = Mock()
    push = AsyncMock()
    monkeypatch.setattr(settings, "airtable_sync_enabled", True)
    monkeypatch.setattr(airtable_sync, "sync_invoice", sync)
    monkeypatch.setattr(xero_sync, "push_invoice_to_xero", push)

    result = await invoice_worker._run_pipeline(str(invoice_id))

    sync.assert_called_once()
    payload = sync.call_args.args[0]
    assert payload["status"] == result["status"] == "done"
    assert payload["confidence_score"] == result["confidence"]
    push.assert_not_awaited()


@pytest_asyncio.fixture
async def xero_push(pipeline_invoice, monkeypatch):
    invoice_id, _, _ = pipeline_invoice
    monkeypatch.setattr(settings, "xero_enabled", True)
    monkeypatch.setattr(settings, "xero_client_id", "mock-client")
    monkeypatch.setattr(settings, "xero_bill_account_code", "453", raising=False)
    sdk_push = Mock(return_value="mock-bill-id")
    monkeypatch.setattr(xero_sync.XeroClient, "push_invoice", sdk_push)
    async with async_session_factory() as session:
        saved = await session.get(Invoice, invoice_id)
        organization = Organization(name="Mock company")
        session.add(organization)
        await session.flush()
        saved.organization_id = organization.id
        session.add(
            XeroCredential(
                organization_id=organization.id,
                access_token="fake",
                refresh_token="fake",
                tenant_id="mock-tenant",
                token_expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
            )
        )
        await session.commit()
    return sdk_push


async def test_pipeline_pushes_once_without_waiting_for_approval(
    pipeline_invoice, xero_push, monkeypatch
):
    invoice_id, _, _ = pipeline_invoice
    monkeypatch.setattr(settings, "approval_threshold", 0)
    monkeypatch.setattr(approval, "send_approval_email", Mock())
    await invoice_worker._run_pipeline(str(invoice_id))
    await invoice_worker._run_pipeline(str(invoice_id))
    xero_push.assert_called_once()
    async with async_session_factory() as session:
        saved = await session.get(Invoice, invoice_id)
        assert saved.approval_status == ApprovalStatus.pending_approval
        assert saved.xero_invoice_id == "mock-bill-id"


async def test_human_review_pushes_held_invoice(pipeline_invoice, xero_push, monkeypatch, client):
    invoice_id, _, _ = pipeline_invoice
    monkeypatch.setattr(settings, "confidence_threshold", 0.99)
    result = await invoice_worker._run_pipeline(str(invoice_id))
    assert result["status"] == "needs_review"
    xero_push.assert_not_called()

    response = await client.patch(f"/api/v1/invoices/{invoice_id}/review", json={"corrections": []})

    assert response.status_code == 200
    xero_push.assert_called_once()


async def test_approval_error_holds_invoice_and_blocks_xero(
    pipeline_invoice, xero_push, monkeypatch
):
    invoice_id, _, _ = pipeline_invoice
    monkeypatch.setattr(settings, "approval_threshold", 0)
    monkeypatch.setattr(settings, "smtp_host", "smtp.invalid")
    monkeypatch.setattr(approval.smtplib, "SMTP", Mock(side_effect=OSError("SMTP failed")))

    result = await invoice_worker._run_pipeline(str(invoice_id))

    assert result["status"] == "needs_review"
    xero_push.assert_not_called()


async def test_pipeline_holds_invoice_after_two_invalid_model_replies(pipeline_invoice):
    invoice_id, _, model = pipeline_invoice
    model.return_value = {"vendor": {"name": "Nested, unsupported output"}}

    result = await invoice_worker._run_pipeline(str(invoice_id))

    assert model.call_count == 2
    assert result["status"] == "needs_review"
    async with async_session_factory() as session:
        saved = await session.get(Invoice, invoice_id)
        assert saved.status == InvoiceStatus.needs_review
        assert saved.needs_review


async def test_reprocessing_reuses_po_match_and_approval(pipeline_invoice, monkeypatch):
    invoice_id, _, _ = pipeline_invoice
    send_email = Mock()
    monkeypatch.setattr(settings, "approval_threshold", 0)
    monkeypatch.setattr(approval, "send_approval_email", send_email)
    async with async_session_factory() as session:
        session.add(PurchaseOrder(po_number="TEST-001", vendor_name="Test Supplier"))
        await session.commit()

    for _ in range(2):
        result = await invoice_worker._run_pipeline(str(invoice_id))
        assert result["status"] == "done", result

    send_email.assert_called_once()
    async with async_session_factory() as session:
        assert len((await session.scalars(select(POMatch))).all()) == 1
        assert len((await session.scalars(select(ApprovalToken))).all()) == 1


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


async def test_pipeline_holds_a_duplicate_and_does_not_auto_approve(pipeline_invoice):
    invoice_id, content, _ = pipeline_invoice
    await invoice_worker._run_pipeline(str(invoice_id))
    async with async_session_factory() as session:
        copy = Invoice(
            file_path=storage.save("pipeline/copy.png", content),
            original_filename="copy.png",
            file_type="png",
            file_size=len(content),
        )
        session.add(copy)
        await session.commit()

    result = await invoice_worker._run_pipeline(str(copy.id))

    assert result["status"] == "needs_review", result
    async with async_session_factory() as session:
        saved = await session.get(Invoice, copy.id)
        assert (saved.is_duplicate, saved.approval_status) == (
            True,
            ApprovalStatus.pending_approval,
        )
