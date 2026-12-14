"""Tests for the FastAPI invoice routes."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from httpx import AsyncClient

from app.models.extracted_data import ExtractedData
from app.models.invoice import Invoice, InvoiceStatus
from app.models.organization import Organization


@pytest.fixture
async def reviewed_invoice(db_session):
    now = datetime.now(UTC)
    invoice = Invoice(
        status=InvoiceStatus.needs_review,
        needs_review=True,
        file_path="test.pdf",
        original_filename="test.pdf",
        file_type="pdf",
        file_size=100,
        created_at=now - timedelta(seconds=60),
        processed_at=now,
        extracted_data=ExtractedData(vendor_name="Acme", currency="EUR", grand_total=20),
    )
    db_session.add(invoice)
    await db_session.flush()
    return invoice


async def test_dashboard_stats_aggregate_saved_invoices(client, reviewed_invoice):
    response = await client.get("/api/v1/invoices/stats")
    assert response.status_code == 200
    data = response.json()
    assert data["total_invoices"] == data["needs_review"] == 1
    assert data["total_amount_by_currency"] == {"EUR": 20.0}
    assert data["avg_processing_time_seconds"] == pytest.approx(60, abs=0.01)
    assert data["monthly_spend"] == [
        {"month": reviewed_invoice.created_at.strftime("%Y-%m"), "total": 20.0, "count": 1}
    ]


async def test_vendor_filter_returns_only_matching_invoices(client, db_session, reviewed_invoice):
    db_session.add(
        Invoice(file_path="other.pdf", original_filename="other.pdf", file_type="pdf", file_size=10)
    )
    response = await client.get("/api/v1/invoices", params={"vendor_name": "aCmE"})
    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert [item["id"] for item in response.json()["items"]] == [str(reviewed_invoice.id)]


async def test_review_persists_typed_corrections(client, db_session, reviewed_invoice):
    response = await client.patch(
        f"/api/v1/invoices/{reviewed_invoice.id}/review",
        json={
            "corrections": [
                {"field_name": "issue_date", "corrected_value": "2026-02-03"},
                {"field_name": "grand_total", "corrected_value": "32.45"},
            ]
        },
    )
    assert response.status_code == 200
    assert response.json()["corrections_applied"] == 2
    await db_session.refresh(reviewed_invoice.extracted_data)
    assert reviewed_invoice.extracted_data.issue_date == date(2026, 2, 3)
    assert reviewed_invoice.extracted_data.grand_total == Decimal("32.45")


@pytest.mark.parametrize(
    ("field", "value"),
    [("invoice_id", "invalid"), ("issue_date", "yesterday"), ("grand_total", "NaN")],
)
async def test_review_rejects_invalid_corrections(client, reviewed_invoice, field, value):
    response = await client.patch(
        f"/api/v1/invoices/{reviewed_invoice.id}/review",
        json={"corrections": [{"field_name": field, "corrected_value": value}]},
    )
    assert response.status_code == 422
    assert reviewed_invoice.status == InvoiceStatus.needs_review


async def test_webhook_settings_use_zero_uuid(client, db_session):
    route = "/api/v1/settings/webhook"
    assert (await client.get(route)).json()["configured"] is False
    response = await client.post(route, json={"url": "https://hooks.invalid/test"})
    assert response.status_code == 200
    configured = await client.get(route, params={"organization_id": "default"})
    assert configured.json()["url"] == "https://hooks.invalid/test"
    assert await db_session.get(Organization, UUID(int=0)) is not None


class TestUploadAPI:
    async def test_upload_pdf(self, client: AsyncClient, sample_pdf_bytes: bytes):
        resp = await client.post(
            "/api/v1/invoices/upload",
            files={"file": ("test.pdf", sample_pdf_bytes, "application/pdf")},
        )
        assert resp.status_code == 201
        data = resp.json()
        assert data["filename"] == "test.pdf"
        assert data["status"] == "pending"
        assert "id" in data

    async def test_upload_invalid_type(self, client: AsyncClient):
        resp = await client.post(
            "/api/v1/invoices/upload",
            files={"file": ("test.exe", b"content", "application/x-msdownload")},
        )
        assert resp.status_code == 400  # IngestionError caught by handler

    async def test_upload_batch(self, client: AsyncClient, sample_pdf_bytes: bytes):
        files = [
            ("files", ("a.pdf", sample_pdf_bytes, "application/pdf")),
            ("files", ("b.pdf", sample_pdf_bytes, "application/pdf")),
        ]
        resp = await client.post("/api/v1/invoices/upload/batch", files=files)
        assert resp.status_code == 201
        data = resp.json()
        assert len(data) == 2


class TestListInvoicesAPI:
    async def test_empty_list(self, client: AsyncClient):
        resp = await client.get("/api/v1/invoices")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 0
        assert data["items"] == []

    async def test_with_invoice(self, client: AsyncClient, sample_pdf_bytes: bytes):
        # Upload first
        await client.post(
            "/api/v1/invoices/upload",
            files={"file": ("test.pdf", sample_pdf_bytes, "application/pdf")},
        )

        resp = await client.get("/api/v1/invoices")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 1
        assert data["items"][0]["original_filename"] == "test.pdf"


class TestInvoiceDetailAPI:
    async def test_get_nonexistent(self, client: AsyncClient):
        resp = await client.get("/api/v1/invoices/00000000-0000-0000-0000-000000000000")
        assert resp.status_code == 404

    async def test_get_existing(self, client: AsyncClient, sample_pdf_bytes: bytes):
        upload = await client.post(
            "/api/v1/invoices/upload",
            files={"file": ("test.pdf", sample_pdf_bytes, "application/pdf")},
        )
        inv_id = upload.json()["id"]

        resp = await client.get(f"/api/v1/invoices/{inv_id}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["id"] == inv_id
        assert data["original_filename"] == "test.pdf"


class TestHealthEndpoint:
    async def test_health_check(self, client: AsyncClient):
        resp = await client.get("/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert "app" in data
