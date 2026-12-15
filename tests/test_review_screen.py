import io
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PIL import Image

from app.core.storage import storage
from app.models.approval_token import ApprovalToken
from app.models.extraction_confidence import ExtractionConfidence
from app.models.invoice import Invoice, InvoiceStatus
from app.models.line_item import LineItem
from app.models.vendor import Vendor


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


async def test_confirmed_line_accounts_teach_future_same_vendor_suggestions(client, db_session):
    vendor = Vendor(canonical_name="Supplier")
    db_session.add(vendor)
    await db_session.flush()
    older = await _invoice(db_session)
    earlier = await _invoice(db_session)
    current = await _invoice(db_session, InvoiceStatus.needs_review)
    old_line, earlier_line, current_line = [
        LineItem(invoice_id=invoice.id, line_number=1, description=" Paper  Rolls ")
        for invoice in (older, earlier, current)
    ]
    for day, invoice in enumerate((older, earlier, current), start=1):
        invoice.created_at = datetime(2026, 1, day, tzinfo=UTC)
        invoice.vendor_id = vendor.id
    old_line.account_code = "410"
    db_session.add_all((old_line, earlier_line, current_line))
    await db_session.commit()
    url = f"/api/v1/invoices/{current.id}"
    endpoint = f"/api/v1/invoices/{earlier.id}/lines/{earlier_line.id}/account"

    async def suggestion():
        detail = (await client.get(url)).json()
        assert detail["status"] == "needs_review"
        assert detail["line_items"][0]["account_code"] is None
        return detail["line_items"][0]["account_suggestion"]

    assert (await suggestion())["account_code"] == "410"
    assert (await client.put(endpoint, json={"account_code": "420"})).status_code == 200
    assert await suggestion() is None  # A tie does not suggest a code.
    assert (await client.put(endpoint, json={"account_code": "410"})).status_code == 200
    assert await suggestion() == {
        "account_code": "410",
        "confidence": 1.0,
        "matching_lines": 2,
    }
    assert (
        await client.put(f"{url}/lines/{earlier_line.id}/account", json={"account_code": "999"})
    ).status_code == 404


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
