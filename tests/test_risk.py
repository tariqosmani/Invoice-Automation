"""F3 risk checks: flags, what they block, and clearing them."""

from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.config import settings
from app.models.approval_token import ApprovalToken
from app.models.extracted_data import ExtractedData
from app.models.invoice import ApprovalStatus, Invoice, InvoiceStatus
from app.models.line_item import LineItem
from app.models.processing_log import ProcessingLog
from app.models.risk import RiskFlag, VendorBankDetails
from app.models.vendor import Vendor
from app.services import xero_sync
from app.services.approval import redeem_approval_token
from app.services.ingestion import create_invoice_record
from app.services.risk import run_risk_checks


async def _invoice(db, content=None, lines=(), status=InvoiceStatus.done, vendor=None, **data):
    """A processed invoice. Distinct content unless a test passes the same bytes twice."""
    content = content or f"file {datetime.utcnow().timestamp()} {data}".encode()
    invoice = await create_invoice_record(db, "scan.png", content)
    invoice.status = status
    invoice.vendor_id = vendor.id if vendor else None
    data = {"vendor_name": "Test Supplier", "grand_total": Decimal("100.00")} | data
    db.add(ExtractedData(invoice_id=invoice.id, **data))
    for number, net in enumerate(lines, start=1):
        db.add(LineItem(invoice_id=invoice.id, line_number=number, net_amount=net))
    await db.commit()
    return invoice


async def _codes(db, invoice) -> set[str]:
    flags = await run_risk_checks(db, invoice.id)
    await db.commit()
    return {flag.code for flag in flags}


async def _vendor(db, **bank) -> Vendor:
    vendor = Vendor(canonical_name="Test Supplier")
    db.add(vendor)
    await db.flush()
    if bank:
        db.add(VendorBankDetails(vendor_id=vendor.id, updated_by="Sam", **bank))
    await db.commit()
    return vendor


async def test_clean_invoice_has_no_flags(db_session):
    invoice = await _invoice(db_session, invoice_number="INV-1")
    assert await _codes(db_session, invoice) == set()
    assert invoice.status == InvoiceStatus.done


async def test_same_file(db_session):
    await _invoice(db_session, content=b"same", invoice_number="A-1", grand_total=1)
    second = await _invoice(db_session, content=b"same", invoice_number="B-2", grand_total=2)

    assert await _codes(db_session, second) == {"same_file"}
    assert (second.status, second.needs_review, second.is_duplicate) == (
        InvoiceStatus.needs_review,
        True,
        True,
    )


async def test_same_vendor_and_number_after_normalising(db_session):
    await _invoice(db_session, vendor_name="Acme GmbH", invoice_number="INV-0042")
    second = await _invoice(
        db_session, vendor_name="ACME", invoice_number="inv 42", grand_total=Decimal("7.00")
    )
    assert await _codes(db_session, second) == {"same_number"}


async def test_same_amount_and_near_date(db_session):
    await _invoice(db_session, invoice_number="1", issue_date=date(2026, 3, 1))
    near = await _invoice(db_session, invoice_number="2", issue_date=date(2026, 3, 4))
    next_month = await _invoice(db_session, invoice_number="3", issue_date=date(2026, 4, 4))

    assert await _codes(db_session, near) == {"similar_invoice"}
    assert await _codes(db_session, next_month) == set()


async def test_bank_details_differ_from_vendor_record(db_session):
    vendor = await _vendor(db_session, iban="DE89 3704 0044 0532 0130 00")
    same = await _invoice(
        db_session,
        vendor=vendor,
        invoice_number="1",
        grand_total=1,
        vendor_bank_iban="de89370400440532013000",
    )
    changed = await _invoice(
        db_session,
        vendor=vendor,
        invoice_number="2",
        grand_total=2,
        vendor_bank_iban="GB33BUKB20201555555555",
    )
    other_kind = await _invoice(
        db_session,
        vendor=vendor,
        invoice_number="3",
        grand_total=3,
        vendor_bank_account="12345678",
    )

    assert await _codes(db_session, same) == set()
    assert await _codes(db_session, changed) == {"bank_changed"}
    assert await _codes(db_session, other_kind) == {"bank_changed"}


async def test_amount_far_above_usual(db_session):
    for number, total in enumerate((90, 100, 110)):
        await _invoice(db_session, invoice_number=str(number), grand_total=total)
    normal = await _invoice(db_session, invoice_number="n", grand_total=150)
    large = await _invoice(db_session, invoice_number="l", grand_total=1000)

    assert await _codes(db_session, normal) == set()
    assert await _codes(db_session, large) == {"unusual_amount"}


@pytest.mark.parametrize(
    "data, lines",
    [
        ({"subtotal": 100, "tax_total": 20, "grand_total": 150}, ()),
        ({"subtotal": 100, "grand_total": 100}, (40, 40)),
    ],
)
async def test_totals_do_not_add_up(db_session, data, lines):
    invoice = await _invoice(db_session, lines=lines, invoice_number="1", **data)
    assert await _codes(db_session, invoice) == {"totals"}


async def _flagged(db) -> tuple[Invoice, RiskFlag]:
    invoice = await _invoice(db, invoice_number="1", subtotal=10, grand_total=100)
    (flag,) = await run_risk_checks(db, invoice.id)
    await db.commit()
    return invoice, flag


async def _clear(client, invoice, flag, name="Dana"):
    url = f"/api/v1/invoices/{invoice.id}/flags/{flag.id}/clear"
    return await client.post(url, json={"cleared_by": name, "note": "Checked with supplier"})


async def test_flag_blocks_approval_email_link_and_xero(client, db_session, monkeypatch):
    invoice, _ = await _flagged(db_session)
    token = ApprovalToken(
        invoice_id=invoice.id,
        token="t" * 20,
        approver_email="a@example.test",
        expires_at=datetime.utcnow() + timedelta(days=1),
    )
    db_session.add(token)
    # Even if something else marks it done, the open flag still blocks.
    invoice.status = InvoiceStatus.done
    await db_session.commit()

    assert (await client.post(f"/api/v1/invoices/{invoice.id}/approve")).status_code == 409
    assert (await redeem_approval_token(db_session, token.token, "approved"))["success"] is False

    monkeypatch.setattr(settings, "xero_enabled", True)
    monkeypatch.setattr(settings, "xero_bill_account_code", "400")
    monkeypatch.setattr(settings, "xero_client_id", "test")
    credential = AsyncMock(return_value=None)
    monkeypatch.setattr(xero_sync, "get_valid_credential", credential)
    assert await xero_sync.push_invoice_to_xero(db_session, invoice) is None
    credential.assert_not_called()


async def test_flag_closes_links_already_sent_and_auto_approval(db_session):
    invoice = await _invoice(db_session, invoice_number="1", subtotal=10, grand_total=100)
    invoice.approval_status = ApprovalStatus.auto_approved
    token = ApprovalToken(
        invoice_id=invoice.id,
        token="s" * 20,
        approver_email="a@example.test",
        expires_at=datetime.utcnow() + timedelta(days=1),
    )
    db_session.add(token)
    await db_session.commit()

    await _codes(db_session, invoice)

    await db_session.refresh(token)
    assert token.used_at is not None
    assert invoice.approval_status == ApprovalStatus.pending_approval


async def test_saving_a_review_cannot_get_round_a_flag(client, db_session):
    invoice, _ = await _flagged(db_session)

    # Fixing the number that caused the flag does not remove the flag.
    response = await client.patch(
        f"/api/v1/invoices/{invoice.id}/review",
        json={"corrections": [{"field_name": "subtotal", "corrected_value": "100"}]},
    )

    assert response.json()["status"] == "needs_review"
    body = (await client.get(f"/api/v1/invoices/{invoice.id}")).json()
    assert [flag["code"] for flag in body["risk_flags"]] == ["totals"]
    assert body["risk_flags"][0]["cleared_at"] is None


async def test_saving_a_review_runs_the_checks_again(client, db_session):
    await _invoice(db_session, invoice_number="INV-9")
    typo = await _invoice(
        db_session,
        status=InvoiceStatus.needs_review,
        invoice_number="INV-8",
        grand_total=Decimal("5.00"),
    )

    response = await client.patch(
        f"/api/v1/invoices/{typo.id}/review",
        json={"corrections": [{"field_name": "invoice_number", "corrected_value": "INV-9"}]},
    )

    assert response.json()["status"] == "needs_review"


async def test_clearing_needs_a_name_and_is_audited(client, db_session):
    invoice, flag = await _flagged(db_session)

    assert (await _clear(client, invoice, flag, name="  ")).status_code == 422
    assert (await _clear(client, invoice, flag)).status_code == 200
    assert (await _clear(client, invoice, flag)).status_code == 409

    await db_session.refresh(flag)
    assert (flag.cleared_by, flag.cleared_at is not None) == ("Dana", True)
    log = await db_session.scalar(select(ProcessingLog).where(ProcessingLog.status == "cleared"))
    assert "Dana" in log.message and "Checked with supplier" in log.message

    # The same finding is not raised again, so the invoice can now be finished.
    review = await client.patch(f"/api/v1/invoices/{invoice.id}/review", json={"corrections": []})
    assert review.json()["status"] == "done"
    assert (await client.post(f"/api/v1/invoices/{invoice.id}/approve")).status_code == 200


async def test_vendor_bank_details_change_only_by_the_explicit_action(client, db_session):
    vendor = await _vendor(db_session, iban="DE89370400440532013000")
    url = f"/api/v1/vendors/{vendor.id}"

    await client.patch(url, json={"bank_iban": "GB33BUKB20201555555555"})
    record = await db_session.get(VendorBankDetails, vendor.id)
    assert record.iban == "DE89370400440532013000"

    assert (await client.put(f"{url}/bank-details", json={"iban": "GB33"})).status_code == 422
    response = await client.put(
        f"{url}/bank-details", json={"changed_by": "Dana", "iban": "GB33BUKB20201555555555"}
    )
    assert response.status_code == 200
    await db_session.refresh(record)
    assert (record.iban, record.updated_by) == ("GB33BUKB20201555555555", "Dana")


async def test_deleting_an_invoice_removes_its_flags(client, db_session):
    invoice, _ = await _flagged(db_session)
    assert (await client.delete(f"/api/v1/invoices/{invoice.id}")).status_code == 200
    assert await db_session.scalar(select(RiskFlag)) is None


@pytest.mark.parametrize("status", [InvoiceStatus.needs_review, InvoiceStatus.failed])
async def test_email_link_cannot_approve_an_invoice_waiting_for_review(db_session, status):
    invoice = await _invoice(db_session, status=status, invoice_number="1")
    token = ApprovalToken(
        invoice_id=invoice.id,
        token="r" * 20,
        approver_email="a@example.test",
        expires_at=datetime.utcnow() + timedelta(days=1),
    )
    db_session.add(token)
    await db_session.commit()

    refused = await redeem_approval_token(db_session, token.token, "approved")
    assert refused == {"success": False, "error": "Review the invoice before approving it"}

    # The link is not used up: it works once the review is done.
    invoice.status = InvoiceStatus.done
    await db_session.commit()
    assert (await redeem_approval_token(db_session, token.token, "approved"))["success"]
