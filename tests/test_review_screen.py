import io
from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image

from app.core.storage import storage
from app.models.approval_token import ApprovalToken
from app.models.extraction_confidence import ExtractionConfidence
from app.models.invoice import Invoice, InvoiceStatus


async def _invoice(db_session, status=InvoiceStatus.done) -> Invoice:
    buffer = io.BytesIO()
    Image.new("RGB", (10, 10), "white").save(buffer, format="PNG")
    invoice = Invoice(
        file_path=storage.save("scan.png", buffer.getvalue()),
        original_filename="scan.png",
        file_type="png",
        file_size=buffer.tell(),
        status=status,
    )
    db_session.add(invoice)
    await db_session.commit()
    return invoice


@pytest.mark.asyncio
async def test_detail_has_approval_status_and_confidence(client, db_session):
    invoice = await _invoice(db_session)
    for field, reviewed in (("currency", False), ("po_number", True)):
        db_session.add(
            ExtractionConfidence(
                invoice_id=invoice.id, field_name=field, confidence=0.4, reviewed=reviewed
            )
        )
    await db_session.commit()

    body = (await client.get(f"/api/v1/invoices/{invoice.id}")).json()

    assert body["approval_status"] == "pending_approval"
    assert body["confidence"] == {"currency": 0.4, "po_number": 1.0}


@pytest.mark.asyncio
async def test_pages_are_images(client, db_session):
    invoice = await _invoice(db_session)
    pages = (await client.get(f"/api/v1/invoices/{invoice.id}/pages")).json()["pages"]
    assert len(pages) == 1
    assert pages[0].startswith("data:image/png;base64,")


@pytest.mark.asyncio
async def test_approve_once_and_close_email_links(client, db_session):
    invoice = await _invoice(db_session)
    token = ApprovalToken(
        invoice_id=invoice.id,
        token="t" * 20,
        approver_email="a@example.test",
        expires_at=datetime(2099, 1, 1),
    )
    db_session.add(token)
    await db_session.commit()

    response = await client.post(f"/api/v1/invoices/{invoice.id}/approve")

    assert response.json()["approval_status"] == "approved"
    await db_session.refresh(token)
    assert token.used_at is not None
    assert (await client.post(f"/api/v1/invoices/{invoice.id}/reject")).status_code == 409


@pytest.mark.asyncio
async def test_held_invoice_cannot_be_approved_but_can_be_rejected(client, db_session):
    invoice = await _invoice(db_session, InvoiceStatus.needs_review)
    assert (await client.post(f"/api/v1/invoices/{invoice.id}/approve")).status_code == 409
    assert (await client.post(f"/api/v1/invoices/{invoice.id}/reject")).status_code == 200


@pytest.mark.asyncio
async def test_review_page_is_served_and_never_builds_html_from_data(client):
    page = await client.get("/review")
    assert page.status_code == 200
    assert "script-src 'self'" in page.headers["content-security-policy"]
    script = await client.get("/static/review.js")
    assert script.status_code == 200
    source = Path("app/static/review.js").read_text(encoding="utf-8")
    assert not any(bad in source for bad in ("innerHTML", "insertAdjacentHTML", "document.write"))


@pytest.mark.asyncio
async def test_empty_invoice_cannot_be_marked_reviewed(client, db_session):
    invoice = await _invoice(db_session, InvoiceStatus.failed)
    url = f"/api/v1/invoices/{invoice.id}/review"

    assert (await client.patch(url, json={"corrections": []})).status_code == 422

    filled = [
        {"field_name": "vendor_name", "corrected_value": "Test Supplier"},
        {"field_name": "grand_total", "corrected_value": "100.00"},
    ]
    assert (await client.patch(url, json={"corrections": filled})).json()["status"] == "done"
