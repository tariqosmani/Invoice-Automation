"""Tests for Xero sync service."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import text
from xero_python.accounting import CurrencyCode
from xero_python.exceptions import ApiException

from app.config import settings
from app.models.extracted_data import ExtractedData
from app.models.invoice import ApprovalStatus, Invoice, InvoiceStatus
from app.models.line_item import LineItem
from app.models.organization import Organization
from app.models.xero_credential import XeroCredential
from app.services import xero_sync
from app.services.xero_client import XeroClient, build_invoice_model
from app.services.xero_sync import _build_xero_invoice


async def test_xero_tokens_are_encrypted_on_write_and_legacy_rows_are_readable(db_session):
    org = Organization(name="Encryption test")
    db_session.add(org)
    await db_session.flush()
    credential = XeroCredential(
        organization_id=org.id,
        access_token="mock-access-token",
        refresh_token="mock-refresh-token",
        token_expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
    )
    db_session.add(credential)
    await db_session.flush()
    raw = (
        await db_session.execute(text("SELECT access_token, refresh_token FROM xero_credentials"))
    ).one()
    assert all(value.startswith("fernet:v1:") for value in raw)
    assert "mock-access-token" not in raw.access_token
    assert "mock-refresh-token" not in raw.refresh_token
    await db_session.refresh(credential)
    assert credential.access_token == "mock-access-token"
    assert credential.refresh_token == "mock-refresh-token"

    await db_session.execute(text("UPDATE xero_credentials SET access_token = 'legacy-token'"))
    await db_session.refresh(credential)
    assert credential.access_token == "legacy-token"


@pytest.fixture(autouse=True)
def bill_account(monkeypatch):
    monkeypatch.setattr(settings, "xero_bill_account_code", "453", raising=False)


class TestBuildXeroInvoice:
    def test_basic_mapping(self):
        invoice_id = uuid.uuid4()
        invoice = Invoice(
            id=invoice_id,
            status=InvoiceStatus.done,
            original_filename="test.pdf",
            file_path="test.pdf",
            file_type="pdf",
            file_size=100,
        )
        invoice.extracted_data = ExtractedData(
            id=uuid.uuid4(),
            invoice_id=invoice_id,
            vendor_name="Acme Corp",
            invoice_number="INV-001",
            issue_date=date(2025, 1, 15),
            due_date=date(2025, 2, 15),
            currency="USD",
            subtotal=Decimal("100.00"),
            tax_total=Decimal("10.00"),
            grand_total=Decimal("110.00"),
        )
        invoice.line_items = [
            LineItem(
                id=uuid.uuid4(),
                invoice_id=invoice_id,
                line_number=1,
                description="Widget",
                quantity=Decimal("2"),
                unit_price=Decimal("50.00"),
            )
        ]

        payload = _build_xero_invoice(invoice)
        assert payload["Type"] == "ACCPAY"
        assert payload["Contact"]["Name"] == "Acme Corp"
        assert payload["InvoiceNumber"] == "INV-001"
        assert payload["CurrencyCode"] == CurrencyCode.USD
        assert len(payload["LineItems"]) == 1
        assert payload["LineItems"][0]["Description"] == "Widget"
        assert payload["LineItems"][0]["Quantity"] == 2.0
        assert payload["LineItems"][0]["AccountCode"] == "453"
        invoice.line_items[0].account_code = "610"
        assert _build_xero_invoice(invoice)["LineItems"][0]["AccountCode"] == "610"

    def test_no_extracted_data_raises(self):
        invoice = Invoice(
            id=uuid.uuid4(),
            status=InvoiceStatus.done,
            original_filename="test.pdf",
            file_path="test.pdf",
            file_type="pdf",
            file_size=100,
        )
        with pytest.raises(ValueError, match="no extracted data"):
            _build_xero_invoice(invoice)

    def test_empty_line_items(self):
        invoice_id = uuid.uuid4()
        invoice = Invoice(
            id=invoice_id,
            status=InvoiceStatus.done,
            original_filename="test.pdf",
            file_path="test.pdf",
            file_type="pdf",
            file_size=100,
        )
        invoice.extracted_data = ExtractedData(
            id=uuid.uuid4(),
            invoice_id=invoice_id,
            vendor_name="Vendor Inc",
            invoice_number="INV-002",
            currency="EUR",
            grand_total=Decimal("200.00"),
        )
        invoice.line_items = []

        payload = _build_xero_invoice(invoice)
        assert len(payload["LineItems"]) == 1  # Default fallback
        assert payload["Contact"]["Name"] == "Vendor Inc"


class TestBuildInvoiceModel:
    """Tests for the SDK model builder (module-level function)."""

    def test_basic_sdk_model(self):
        invoice_id = uuid.uuid4()
        invoice = Invoice(
            id=invoice_id,
            status=InvoiceStatus.done,
            original_filename="test.pdf",
            file_path="test.pdf",
            file_type="pdf",
            file_size=100,
        )
        invoice.extracted_data = ExtractedData(
            id=uuid.uuid4(),
            invoice_id=invoice_id,
            vendor_name="Acme Corp",
            invoice_number="INV-001",
            issue_date=date(2025, 1, 15),
            currency="EUR",
            subtotal=Decimal("100.00"),
            tax_total=Decimal("10.00"),
            grand_total=Decimal("110.00"),
        )
        invoice.line_items = [
            LineItem(
                id=uuid.uuid4(),
                invoice_id=invoice_id,
                description="Widget",
                quantity=Decimal("2"),
                unit_price=Decimal("50.00"),
                tax_amount=Decimal("10.00"),
            )
        ]

        sdk_invoice = build_invoice_model(invoice)
        assert sdk_invoice.type == "ACCPAY"
        assert sdk_invoice.contact.name == "Acme Corp"
        assert sdk_invoice.invoice_number == "INV-001"
        assert sdk_invoice.currency_code == CurrencyCode.EUR
        assert sdk_invoice.due_date == date(2025, 2, 14)
        assert sdk_invoice.status == "AUTHORISED"
        assert len(sdk_invoice.line_items) == 1
        assert sdk_invoice.line_items[0].description == "Widget"
        assert sdk_invoice.line_items[0].quantity == 2.0
        assert sdk_invoice.line_items[0].unit_amount == 50.0
        assert sdk_invoice.line_items[0].tax_amount == 10.0
        assert sdk_invoice.sub_total == 100.0
        assert sdk_invoice.total_tax == 10.0
        assert sdk_invoice.total == 110.0

    def test_no_extracted_data_raises(self):
        invoice = Invoice(
            id=uuid.uuid4(),
            status=InvoiceStatus.done,
            original_filename="test.pdf",
            file_path="test.pdf",
            file_type="pdf",
            file_size=100,
        )
        with pytest.raises(ValueError, match="no extracted data"):
            build_invoice_model(invoice)

    def test_empty_line_items_fallback(self):
        invoice_id = uuid.uuid4()
        invoice = Invoice(
            id=invoice_id,
            status=InvoiceStatus.done,
            original_filename="test.pdf",
            file_path="test.pdf",
            file_type="pdf",
            file_size=100,
        )
        invoice.extracted_data = ExtractedData(
            id=uuid.uuid4(),
            invoice_id=invoice_id,
            vendor_name="Vendor Inc",
            invoice_number="INV-002",
            grand_total=Decimal("20.00"),
        )

        sdk_invoice = build_invoice_model(invoice)
        assert len(sdk_invoice.line_items) == 1  # Default fallback
        assert sdk_invoice.line_items[0].description == "Services"
        assert sdk_invoice.line_items[0].account_code == "453"


class TestXeroClient:
    """Tests for the synchronous XeroClient wrapper."""

    def test_init_requires_token(self):
        cred = XeroCredential(
            organization_id=uuid.uuid4(),
            access_token="",  # Empty token should fail
            refresh_token="refresh",
            token_expires_at=datetime(2026, 12, 31, tzinfo=timezone.utc),
        )
        with pytest.raises(ValueError, match="no access_token"):
            XeroClient(cred)

    def test_push_invoice_no_tenant(self):
        cred = XeroCredential(
            organization_id=uuid.uuid4(),
            access_token="valid-token",
            refresh_token="refresh",
            token_expires_at=datetime(2026, 12, 31, tzinfo=timezone.utc),
            tenant_id=None,
        )
        client = XeroClient(cred)
        invoice = Invoice(
            id=uuid.uuid4(),
            status=InvoiceStatus.done,
            original_filename="test.pdf",
            file_path="test.pdf",
            file_type="pdf",
            file_size=100,
        )
        result = client.push_invoice(invoice)
        assert result is None  # No tenant configured

    def test_push_invoice_no_extracted_data(self):
        cred = XeroCredential(
            organization_id=uuid.uuid4(),
            access_token="valid-token",
            refresh_token="refresh",
            token_expires_at=datetime(2026, 12, 31, tzinfo=timezone.utc),
            tenant_id="tenant-123",
        )
        client = XeroClient(cred)
        invoice = Invoice(
            id=uuid.uuid4(),
            status=InvoiceStatus.done,
            original_filename="test.pdf",
            file_path="test.pdf",
            file_type="pdf",
            file_size=100,
        )
        result = client.push_invoice(invoice)
        assert result is None  # No extracted data = logged and skipped

    @patch("app.services.xero_client.AccountingApi")
    def test_push_invoice_success(self, mock_accounting_api_class):
        """Verify push_invoice calls create_invoices and returns the InvoiceID."""
        # Arrange
        fake_invoice_id = "xero-inv-123"
        mock_api = MagicMock()
        mock_accounting_api_class.return_value = mock_api

        from xero_python.accounting import Invoice as SdkInvoice
        from xero_python.accounting import Invoices

        mock_api.create_invoices.return_value = Invoices(
            invoices=[SdkInvoice(invoice_id=fake_invoice_id)]
        )

        invoice_id = uuid.uuid4()
        invoice = Invoice(
            id=invoice_id,
            status=InvoiceStatus.done,
            original_filename="test.pdf",
            file_path="test.pdf",
            file_type="pdf",
            file_size=100,
        )
        invoice.extracted_data = ExtractedData(
            id=uuid.uuid4(),
            invoice_id=invoice_id,
            vendor_name="Acme Corp",
            invoice_number="INV-001",
            grand_total=Decimal("20.00"),
        )

        cred = XeroCredential(
            organization_id=uuid.uuid4(),
            access_token="valid-token",
            refresh_token="refresh",
            token_expires_at=datetime(2026, 12, 31, tzinfo=timezone.utc),
            tenant_id="tenant-123",
        )
        client = XeroClient(cred)

        # Act
        result = client.push_invoice(invoice)

        # Assert
        assert result == fake_invoice_id
        mock_api.create_invoices.assert_called_once()
        # Verify the call contained our invoice
        call_args = mock_api.create_invoices.call_args[1]
        assert call_args["xero_tenant_id"] == "tenant-123"
        assert call_args["idempotency_key"] == str(invoice_id)

        error = ApiException(
            status=400,
            reason="Invalid invoice",
            http_resp=MagicMock(data="Expense account is invalid"),
        )
        mock_api.create_invoices.side_effect = error
        with patch("app.services.xero_client.logger") as log:
            assert client.push_invoice(invoice) is None
        assert log.error.call_args.args[-1] == "Expense account is invalid"


@pytest.mark.parametrize(
    ("status", "approval", "existing_id", "account"),
    [
        (InvoiceStatus.needs_review, ApprovalStatus.approved, None, "453"),
        (InvoiceStatus.done, ApprovalStatus.rejected, None, "453"),
        (InvoiceStatus.done, ApprovalStatus.pending_approval, "existing", "453"),
        (InvoiceStatus.done, ApprovalStatus.pending_approval, None, ""),
    ],
)
async def test_xero_skips_before_looking_up_credentials(
    monkeypatch, caplog, status, approval, existing_id, account
):
    monkeypatch.setattr(settings, "xero_enabled", True)
    monkeypatch.setattr(settings, "xero_client_id", "mock-client")
    monkeypatch.setattr(settings, "xero_bill_account_code", account)
    credential = AsyncMock()
    monkeypatch.setattr(xero_sync, "get_valid_credential", credential)
    invoice = Invoice(
        organization_id=uuid.UUID(int=0),
        status=status,
        approval_status=approval,
        xero_invoice_id=existing_id,
    )

    assert await xero_sync.push_invoice_to_xero(None, invoice) is None
    credential.assert_not_awaited()
    if not account:
        assert "XERO_BILL_ACCOUNT_CODE" in caplog.text


@pytest.mark.parametrize(
    ("quantity", "price", "net", "tax", "discount", "total", "unit", "tax_type"),
    [
        ("2", None, "80", None, None, "80", 80, "NONE"),
        ("1", "120", None, "20", None, "120", 100, None),
        ("1", "100", None, "18", "10", "108", 90, None),
        ("1", "100", None, None, None, "100", 100, "NONE"),
    ],
)
def test_bill_line_reconciles(quantity, price, net, tax, discount, total, unit, tax_type):
    invoice = Invoice(extracted_data=ExtractedData(grand_total=Decimal(total)))
    invoice.line_items = [
        LineItem(
            quantity=Decimal(quantity),
            unit_price=Decimal(price) if price else None,
            net_amount=Decimal(net) if net else None,
            tax_amount=Decimal(tax) if tax else None,
            discount_amount=Decimal(discount) if discount else None,
        )
    ]
    (line,) = build_invoice_model(invoice).line_items
    assert line.unit_amount == unit
    assert line.tax_type == tax_type
    assert line.quantity * line.unit_amount + line.tax_amount == float(total)


@patch("app.services.xero_client.AccountingApi")
def test_unreconciled_bill_is_held_without_sdk_write(accounting, caplog):
    invoice = Invoice(
        id=uuid.uuid4(),
        status=InvoiceStatus.done,
        extracted_data=ExtractedData(grand_total=Decimal("99")),
        line_items=[LineItem(unit_price=Decimal("80"), tax_amount=Decimal("3"))],
    )
    credential = XeroCredential(
        access_token="mock-token",
        refresh_token="mock-refresh",
        tenant_id="mock-tenant",
        token_expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
    )
    assert XeroClient(credential).push_invoice(invoice) is None
    accounting.assert_not_called()
    assert invoice.status == InvoiceStatus.needs_review
    assert invoice.needs_review
    assert "99" in invoice.error_message
    assert "99" in caplog.text


async def test_amount_mismatch_persists_review_and_processing_log(db_session, monkeypatch):
    from sqlalchemy import select

    from app.models.processing_log import ProcessingLog

    monkeypatch.setattr(settings, "xero_enabled", True)
    monkeypatch.setattr(settings, "xero_client_id", "mock-client")
    organization = Organization(name="Mock company")
    db_session.add(organization)
    await db_session.flush()
    invoice = Invoice(
        organization_id=organization.id,
        status=InvoiceStatus.done,
        file_path="mock.pdf",
        original_filename="mock.pdf",
        file_type="pdf",
        file_size=1,
        extracted_data=ExtractedData(grand_total=Decimal("99")),
        line_items=[LineItem(line_number=1, unit_price=Decimal("80"), tax_amount=Decimal("3"))],
    )
    credential = XeroCredential(
        organization_id=organization.id,
        access_token="mock-token",
        refresh_token="mock-refresh",
        tenant_id="mock-tenant",
        token_expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
    )
    db_session.add_all([invoice, credential])
    await db_session.flush()
    with patch("app.services.xero_client.AccountingApi") as sdk:
        assert await xero_sync.push_invoice_to_xero(db_session, invoice) is None
        sdk.assert_not_called()
    await db_session.refresh(invoice)
    assert invoice.status == InvoiceStatus.needs_review
    assert invoice.xero_invoice_id is None
    log = await db_session.scalar(
        select(ProcessingLog).where(ProcessingLog.invoice_id == invoice.id)
    )
    assert log.status == "needs_review"
    assert log.message == invoice.error_message
