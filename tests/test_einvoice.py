from datetime import date
from decimal import Decimal
from email.message import EmailMessage
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID

import pytest
from pypdf import PdfWriter
from pypdf.generic import ArrayObject, NameObject
from sqlalchemy import func, select

from app.config import settings
from app.core.llm_client import llm_client
from app.models.ai_usage import AIUsage
from app.models.invoice import Invoice
from app.models.purchase_order import PurchaseOrder
from app.models.vendor import Vendor
from app.services import email_monitor, preprocessor
from app.services.einvoice import EInvoiceError, extract_einvoice

SAMPLES = Path(__file__).parent / "fixtures" / "einvoices"
UBL = (SAMPLES / "ubl-invoice.xml").read_bytes()
CII = (SAMPLES / "cii-invoice.xml").read_bytes()


def pdf_with_attachment(name, content, *, associated_only=False):
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.add_attachment(name, content)
    if associated_only:
        names = writer.root_object.pop("/Names")
        files = names["/EmbeddedFiles"]["/Names"]
        writer.root_object[NameObject("/AF")] = ArrayObject([files[1]])
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def test_ubl_preserves_document_currency_and_amounts():
    kind, result = extract_einvoice(UBL, "xml")
    data = result["extracted_data"]
    assert kind == "UBL"
    assert data["currency"] == "EUR"
    assert data["issue_date"] == date(2026, 12, 1)
    assert data["subtotal"] == Decimal("100.00")
    assert data["tax_total"] == Decimal("19.00")
    assert data["discount_total"] == Decimal("5.00")
    assert data["amount_paid"] == Decimal("0.00")
    assert result["line_items"][0]["unit_price"] == Decimal("5.00")
    assert {field["method"] for field in result["confidence_scores"]} == {"rule"}


def test_cii_compact_dates_and_tax_currency():
    xml = CII.replace(
        b'<ram:TaxTotalAmount currencyID="EUR">',
        b'<ram:TaxTotalAmount currencyID="GBP">17</ram:TaxTotalAmount>'
        b'<ram:TaxTotalAmount currencyID="EUR">',
    )
    kind, result = extract_einvoice(xml, "xml")
    data = result["extracted_data"]
    assert kind == "CII"
    assert data["issue_date"] == date(2026, 12, 2)
    assert data["due_date"] == date(2027, 1, 1)
    assert data["tax_total"] == Decimal("20.00")
    assert data["amount_due"] == Decimal("120.00")
    assert data["po_number"] == "PO-CII-1001"
    assert data["vendor_tax_id"] == "FR00000000000"
    assert result["line_items"][0]["item_code"] == "INK-02"


@pytest.mark.parametrize("associated_only", [False, True])
def test_factur_x_recognizes_zugferd_attachment(associated_only):
    pdf = pdf_with_attachment("ZUGFeRD-invoice.xml", CII, associated_only=associated_only)
    assert extract_einvoice(pdf, "pdf")[0] == "Factur-X"


@pytest.mark.parametrize(
    "content",
    [
        b"<Invoice",
        b'<Invoice xmlns="urn:unrelated"/>',
        b'<!DOCTYPE Invoice SYSTEM "file:///unreadable.xml"><Invoice/>',
        b'<!DOCTYPE Invoice [<!ENTITY example "example">]><Invoice>&example;</Invoice>',
        UBL.replace(b"114.00", b"NaN"),
    ],
)
def test_invalid_xml_is_rejected(content):
    with pytest.raises(EInvoiceError):
        extract_einvoice(content, "xml")


@pytest.fixture
def structured_pipeline(monkeypatch):
    monkeypatch.setattr(settings, "run_pipeline_inline", True)
    monkeypatch.setattr(settings, "approval_threshold", 1000)
    model = Mock(side_effect=AssertionError("Structured invoice reached the vision model"))
    render = Mock(side_effect=AssertionError("Structured extraction tried to render pages"))
    monkeypatch.setattr(llm_client, "extract", model)
    monkeypatch.setattr(preprocessor, "convert_to_images", render)
    yield
    model.assert_not_called()
    render.assert_not_called()


@pytest.mark.parametrize(
    ("filename", "number", "vendor", "total", "kind"),
    [
        ("ubl-invoice.xml", "UBL-1001", "Example Paper Supply", "114.00", "UBL"),
        ("cii-invoice.xml", "CII-1001", "Example Ink Supply", "120.00", "CII"),
        ("factur-x-invoice.pdf", "FX-1001", "Example Ink Supply", "120.00", "Factur-X"),
    ],
)
async def test_structured_upload_through_review(
    client, db_session, structured_pipeline, filename, number, vendor, total, kind
):
    content = (SAMPLES / filename).read_bytes()
    mime = "application/xml" if filename.endswith(".xml") else "application/pdf"
    db_session.add_all(
        [Vendor(canonical_name=vendor), PurchaseOrder(po_number=f"PO-{number}", vendor_name=vendor)]
    )
    await db_session.commit()
    response = await client.post(
        "/api/v1/invoices/upload", files={"file": (filename, content, mime)}
    )
    assert response.status_code == 201
    invoice_id = response.json()["id"]
    url = f"/api/v1/invoices/{invoice_id}"
    detail = (await client.get(url)).json()
    assert detail["status"] == "done"
    assert detail["approval_status"] == "auto_approved"
    assert detail["extracted_data"]["invoice_number"] == number
    assert detail["extracted_data"]["vendor_name"] == vendor
    assert detail["vendor_id"]
    saved = await db_session.get(Invoice, UUID(invoice_id))
    assert saved.po_match_status == "matched"
    assert Decimal(str(detail["extracted_data"]["grand_total"])) == Decimal(total)
    assert len(detail["line_items"]) == 1
    logs = (await client.get(f"{url}/log")).json()
    assert {"extraction", "validation", "vendor_matching", "po_matching", "risk"} <= {
        line["step"] for line in logs
    }
    assert any(f"from {kind} XML" in line["message"] for line in logs)
    assert await db_session.scalar(select(func.count()).select_from(AIUsage)) == 0

    preview = await client.get(f"{url}/pages")
    assert preview.status_code == 200
    if mime == "application/xml":
        assert number in preview.json()["xml"]
    else:
        assert preview.json()["pages"][0].startswith("data:image/png;base64,")
    assert (await client.get(f"{url}/file")).content == content


async def test_structured_invoices_use_existing_risk_holds(client, structured_pipeline):
    altered = UBL.replace(b"114.00", b"125.00")
    response = await client.post(
        "/api/v1/invoices/upload", files={"file": ("bad-totals.xml", altered, "application/xml")}
    )
    invoice_id = response.json()["id"]
    detail = (await client.get(f"/api/v1/invoices/{invoice_id}")).json()
    assert detail["status"] == "needs_review"
    assert {flag["code"] for flag in detail["risk_flags"]} == {"totals"}


async def test_recognized_pdf_with_bad_xml_stays_in_review(client, structured_pipeline):
    content = pdf_with_attachment("factur-x.xml", b"<rsm:CrossIndustryInvoice")
    response = await client.post(
        "/api/v1/invoices/upload", files={"file": ("invalid.pdf", content, "application/pdf")}
    )
    invoice_id = response.json()["id"]
    detail = (await client.get(f"/api/v1/invoices/{invoice_id}")).json()
    assert detail["status"] == "needs_review"
    assert "Invoice XML is malformed" in detail["error_message"]


async def test_pdf_with_unrelated_attachment_keeps_visual_extraction(client, monkeypatch):
    monkeypatch.setattr(settings, "run_pipeline_inline", True)
    model = Mock(return_value={"line_items": []})
    monkeypatch.setattr(llm_client, "extract", model)
    content = pdf_with_attachment("appendix.xml", b"<notes/>")
    response = await client.post(
        "/api/v1/invoices/upload", files={"file": ("ordinary.pdf", content, "application/pdf")}
    )
    assert response.status_code == 201
    model.assert_called_once()


async def test_xml_email_attachment_and_eml_upload(client, db_session, structured_pipeline):
    message = EmailMessage()
    message.set_content("Invoice attached.")
    message.add_attachment(UBL, maintype="application", subtype="octet-stream", filename="bill.xml")
    assert await email_monitor._process_email_attachments(message.as_bytes(), b"42") == 1
    invoice = await db_session.scalar(select(Invoice))
    assert invoice.file_type == "xml"
    assert invoice.status == "done"
    assert (await client.get(f"/api/v1/invoices/{invoice.id}")).json()["extracted_data"][
        "invoice_number"
    ] == "UBL-1001"

    response = await client.post(
        "/api/v1/invoices/upload",
        files={"file": ("invoice.eml", message.as_bytes(), "message/rfc822")},
    )
    invoice_id = response.json()["id"]
    detail = (await client.get(f"/api/v1/invoices/{invoice_id}")).json()
    assert detail["extracted_data"]["invoice_number"] == "UBL-1001"
    assert "UBL-1001" in (await client.get(f"/api/v1/invoices/{invoice_id}/pages")).json()["xml"]
