"""Read structured invoice data before the vision pipeline."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal, DecimalException
from io import BytesIO
from pathlib import PurePath
from xml.etree.ElementTree import Element, ParseError, tostring

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring
from pypdf import PdfReader
from pypdf.errors import PyPdfError
from pypdf.generic import EmbeddedFile

from app.config import settings
from app.services.preprocessor import email_attachments

UBL = "urn:oasis:names:specification:ubl:schema:xsd:"
CII = "urn:un:unece:uncefact:data:standard:"
NAMESPACES = {
    "a": UBL + "CommonAggregateComponents-2",
    "b": UBL + "CommonBasicComponents-2",
    "rsm": CII + "CrossIndustryInvoice:100",
    "ram": CII + "ReusableAggregateBusinessInformationEntity:100",
    "udt": CII + "UnqualifiedDataType:100",
}
FACTUR_X_NAMES = {"factur-x.xml", "zugferd-invoice.xml"}
XML_TYPES = {"application/xml", "text/xml"}


class EInvoiceError(ValueError):
    """An identified structured invoice could not be read."""


def _pdf_invoice_xml(content: bytes) -> bytes | None:
    try:
        reader = PdfReader(BytesIO(content))
        if reader.is_encrypted:
            return None
        matches = [
            attachment
            for attachment in reader.attachment_list
            if {attachment.name.lower(), (attachment.alternative_name or "").lower()}
            & FACTUR_X_NAMES
        ]
        if not matches:
            for reference in reader.root_object.get("/AF", []):
                file_spec = reference.get_object()
                name = str(file_spec.get("/UF") or file_spec.get("/F") or "")
                if name.lower() in FACTUR_X_NAMES:
                    matches.append(EmbeddedFile(name, file_spec))
    except (PyPdfError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        # Keep the visual path available for PDFs another renderer can read.
        return None

    if len(matches) > 1:
        raise EInvoiceError("PDF contains multiple structured invoice attachments")
    if matches:
        try:
            return matches[0].content
        except (PyPdfError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            raise EInvoiceError("Could not read the embedded invoice XML") from None
    return None


def find_invoice_xml(content: bytes, file_type: str) -> tuple[bytes, bool] | None:
    """Find the XML document and indicate whether it came from a Factur-X PDF."""
    if file_type == "xml":
        return content, False
    if file_type == "pdf":
        xml = _pdf_invoice_xml(content)
        return (xml, True) if xml is not None else None
    if file_type != "eml":
        return None

    candidates = []
    for part in email_attachments(content):
        suffix = PurePath(part.get_filename() or "").suffix.lower()
        mime = part.get_content_type()
        payload = part.get_payload(decode=True) or b""
        if mime in XML_TYPES or suffix == ".xml":
            candidates.append((payload, False))
        elif mime == "application/pdf" or suffix == ".pdf":
            if (xml := _pdf_invoice_xml(payload)) is not None:
                candidates.append((xml, True))
    if len(candidates) > 1:
        raise EInvoiceError("Email contains multiple structured invoices. Upload them separately.")
    return candidates[0] if candidates else None


def _parse_xml(content: bytes) -> Element:
    if len(content) > settings.max_file_size_bytes:
        raise EInvoiceError("Invoice XML exceeds the file size limit")
    try:
        return fromstring(content, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except (DefusedXmlException, ParseError, ValueError, LookupError):
        raise EInvoiceError(
            "Invoice XML is malformed or contains a prohibited declaration"
        ) from None


def xml_preview(content: bytes) -> str:
    """Provide XML as inert text for the review screen."""
    root = _parse_xml(content)
    try:
        return tostring(root, encoding="unicode")
    except RecursionError:
        raise EInvoiceError("Invoice XML is too deeply nested to preview") from None


def extract_einvoice(content: bytes, file_type: str) -> tuple[str, dict] | None:
    source = find_invoice_xml(content, file_type)
    if source is None:
        return None
    xml, embedded = source
    root = _parse_xml(xml)
    try:
        if root.tag == f"{{{CII}CrossIndustryInvoice:100}}CrossIndustryInvoice":
            document_format = "Factur-X" if embedded else "CII"
            data, lines = _cii(root)
        elif not embedded and root.tag == f"{{{UBL}Invoice-2}}Invoice":
            document_format = "UBL"
            data, lines = _ubl(root)
        else:
            raise EInvoiceError(
                "Expected CII invoice XML" if embedded else "Unsupported invoice XML"
            )
    except EInvoiceError:
        raise
    except (DecimalException, ValueError):
        raise EInvoiceError("Invoice XML contains an invalid date or amount") from None

    return document_format, {
        "extracted_data": data,
        "line_items": [{"line_number": i, **line} for i, line in enumerate(lines, start=1)],
        "confidence_scores": [
            {"field_name": field, "value": value, "confidence": 1.0, "method": "rule"}
            for field, value in data.items()
            if value is not None
        ],
        "raw_extraction": json.dumps(
            {"format": document_format, **data, "line_items": lines}, default=str
        ),
    }


def _find(node: Element, path: str) -> Element:
    result = node.find(path, NAMESPACES)
    return result if result is not None else Element("")


def _text(node: Element, path: str = ".") -> str | None:
    return node.findtext(path, default="", namespaces=NAMESPACES).strip() or None


def _fields(node: Element, **paths: str) -> dict:
    return {field: _text(node, path) for field, path in paths.items()}


def _number(value: str | None) -> Decimal | None:
    if value is None:
        return None
    number = Decimal(value)
    if not number.is_finite() or number.copy_abs() >= Decimal("10000000000"):
        raise ValueError("Amount outside supported range")
    return number


def _amounts(node: Element, **paths: str) -> dict:
    return {field: _number(value) for field, value in _fields(node, **paths).items()}


def _date(node: Element, path: str) -> date | None:
    value = _text(node, path)
    return date.fromisoformat(value) if value else None


def _address(node: Element, *paths: str) -> str | None:
    return ", ".join(value for path in paths if (value := _text(node, path))) or None


def _tax_total(node: Element, path: str, currency: str | None, attribute: str) -> Decimal | None:
    values = node.findall(path, NAMESPACES)
    for value in values:
        if currency and value.get(attribute) == currency:
            return _number(_text(value))
    for value in values:
        if not value.get(attribute):
            return _number(_text(value))
    return None


def _subtotal(
    line_total: Decimal | None,
    charges: Decimal | None,
    net: Decimal | None,
    allowance: Decimal | None,
) -> Decimal | None:
    # The shared checks calculate gross as subtotal + tax - document allowances.
    if line_total is not None:
        return line_total + (charges or 0)
    return net + (allowance or 0) if net is not None else None


def _unit_price(price: Element, amount: str, basis: str) -> Decimal | None:
    value = _number(_text(price, amount))
    base = _number(_text(price, basis))
    if base is not None and base <= 0:
        raise ValueError("Price basis must be positive")
    return value / base if value is not None and base is not None else value


def _invoice_type(code: str | None) -> str:
    # Credit notes use a separate accounting workflow.
    if code in {"81", "83", "261", "381", "396", "532"}:
        raise EInvoiceError("Structured credit notes require manual review")
    return "invoice"


def _ubl_party(party: Element, role: str) -> dict:
    name = _text(party, "a:PartyLegalEntity/b:RegistrationName") or _text(
        party, "a:PartyName/b:Name"
    )
    address = _address(
        _find(party, "a:PostalAddress"),
        "b:StreetName",
        "b:AdditionalStreetName",
        "a:AddressLine/b:Line",
        "b:CityName",
        "b:PostalZone",
        "b:CountrySubentity",
        "a:Country/b:IdentificationCode",
    )
    return {
        f"{role}_name": name,
        f"{role}_address": address,
        f"{role}_tax_id": _text(party, "a:PartyTaxScheme/b:CompanyID"),
    }


def _ubl(root: Element) -> tuple[dict, list[dict]]:
    supplier = _find(root, "a:AccountingSupplierParty/a:Party")
    buyer = _find(root, "a:AccountingCustomerParty/a:Party")
    currency = _text(root, "b:DocumentCurrencyCode")
    totals = _find(root, "a:LegalMonetaryTotal")
    bank = _find(root, "a:PaymentMeans/a:PayeeFinancialAccount")
    account = _find(bank, "b:ID")
    account_id = _text(account)
    is_iban = account.get("schemeID", "").upper() == "IBAN" or (
        account_id
        and account_id[:2].isalpha()
        and account_id[2:4].isdigit()
        and 15 <= len(account_id.replace(" ", "")) <= 34
    )
    data = {
        **_fields(
            root,
            invoice_number="b:ID",
            po_number="a:OrderReference/b:ID",
            payment_terms="a:PaymentTerms/b:Note",
            notes="b:Note",
        ),
        "invoice_type": _invoice_type(_text(root, "b:InvoiceTypeCode")),
        "issue_date": _date(root, "b:IssueDate"),
        "due_date": _date(root, "b:DueDate") or _date(root, "a:PaymentMeans/b:PaymentDueDate"),
        "period_start": _date(root, "a:InvoicePeriod/b:StartDate"),
        "period_end": _date(root, "a:InvoicePeriod/b:EndDate"),
        "currency": currency,
        **_ubl_party(supplier, "vendor"),
        **_ubl_party(buyer, "customer"),
        **_fields(
            supplier,
            vendor_email="a:Contact/b:ElectronicMail",
            vendor_phone="a:Contact/b:Telephone",
        ),
        "vendor_bank_iban": account_id if is_iban else None,
        "vendor_bank_account": account_id if not is_iban else None,
        "vendor_bank_swift": _text(bank, "a:FinancialInstitutionBranch/b:ID"),
        "vendor_bank_name": _text(
            bank, "a:FinancialInstitutionBranch/a:FinancialInstitution/b:Name"
        ),
        "tax_total": _tax_total(root, "a:TaxTotal/b:TaxAmount", currency, "currencyID"),
        **_amounts(
            totals,
            discount_total="b:AllowanceTotalAmount",
            grand_total="b:TaxInclusiveAmount",
            amount_paid="b:PrepaidAmount",
            amount_due="b:PayableAmount",
        ),
    }
    data["subtotal"] = _subtotal(
        _number(_text(totals, "b:LineExtensionAmount")),
        _number(_text(totals, "b:ChargeTotalAmount")),
        _number(_text(totals, "b:TaxExclusiveAmount")),
        data["discount_total"],
    )
    return data, [_ubl_line(line) for line in root.findall("a:InvoiceLine", NAMESPACES)]


def _ubl_line(line: Element) -> dict:
    item = _find(line, "a:Item")
    quantity = _find(line, "b:InvoicedQuantity")
    return {
        "description": _text(item, "b:Name") or _text(item, "b:Description"),
        "item_code": _text(item, "a:SellersItemIdentification/b:ID"),
        "unit": quantity.get("unitCode"),
        "quantity": _number(_text(quantity)),
        "unit_price": _unit_price(_find(line, "a:Price"), "b:PriceAmount", "b:BaseQuantity"),
        "tax_rate": _number(_text(item, "a:ClassifiedTaxCategory/b:Percent")),
        **_amounts(line, net_amount="b:LineExtensionAmount", tax_amount="a:TaxTotal/b:TaxAmount"),
    }


def _cii_party(party: Element, role: str) -> dict:
    tax_ids = party.findall("ram:SpecifiedTaxRegistration/ram:ID", NAMESPACES)
    vat_id = next((_text(tax) for tax in tax_ids if tax.get("schemeID") == "VA"), None)
    return {
        f"{role}_name": _text(party, "ram:Name"),
        f"{role}_address": _address(
            _find(party, "ram:PostalTradeAddress"),
            "ram:LineOne",
            "ram:LineTwo",
            "ram:LineThree",
            "ram:CityName",
            "ram:PostcodeCode",
            "ram:CountrySubDivisionName",
            "ram:CountryID",
        ),
        f"{role}_tax_id": vat_id or (_text(tax_ids[0]) if tax_ids else None),
    }


def _cii(root: Element) -> tuple[dict, list[dict]]:
    document = _find(root, "rsm:ExchangedDocument")
    trade = _find(root, "rsm:SupplyChainTradeTransaction")
    agreement = _find(trade, "ram:ApplicableHeaderTradeAgreement")
    supplier = _find(agreement, "ram:SellerTradeParty")
    buyer = _find(agreement, "ram:BuyerTradeParty")
    settlement = _find(trade, "ram:ApplicableHeaderTradeSettlement")
    terms = _find(settlement, "ram:SpecifiedTradePaymentTerms")
    payment = _find(settlement, "ram:SpecifiedTradeSettlementPaymentMeans")
    totals = _find(settlement, "ram:SpecifiedTradeSettlementHeaderMonetarySummation")
    currency = _text(settlement, "ram:InvoiceCurrencyCode")
    data = {
        **_fields(document, invoice_number="ram:ID", notes="ram:IncludedNote/ram:Content"),
        "invoice_type": _invoice_type(_text(document, "ram:TypeCode")),
        "issue_date": _date(document, "ram:IssueDateTime/udt:DateTimeString"),
        "due_date": _date(terms, "ram:DueDateDateTime/udt:DateTimeString"),
        "period_start": _date(
            settlement, "ram:BillingSpecifiedPeriod/ram:StartDateTime/udt:DateTimeString"
        ),
        "period_end": _date(
            settlement, "ram:BillingSpecifiedPeriod/ram:EndDateTime/udt:DateTimeString"
        ),
        "currency": currency,
        "po_number": _text(agreement, "ram:BuyerOrderReferencedDocument/ram:IssuerAssignedID"),
        "payment_terms": _text(terms, "ram:Description"),
        **_cii_party(supplier, "vendor"),
        **_cii_party(buyer, "customer"),
        **_fields(
            _find(supplier, "ram:DefinedTradeContact"),
            vendor_email="ram:EmailURIUniversalCommunication/ram:URIID",
            vendor_phone="ram:TelephoneUniversalCommunication/ram:CompleteNumber",
        ),
        **_fields(
            payment,
            vendor_bank_iban="ram:PayeePartyCreditorFinancialAccount/ram:IBANID",
            vendor_bank_account="ram:PayeePartyCreditorFinancialAccount/ram:ProprietaryID",
            vendor_bank_swift="ram:PayeeSpecifiedCreditorFinancialInstitution/ram:BICID",
        ),
        "tax_total": _tax_total(totals, "ram:TaxTotalAmount", currency, "currencyID"),
        **_amounts(
            totals,
            discount_total="ram:AllowanceTotalAmount",
            grand_total="ram:GrandTotalAmount",
            amount_paid="ram:TotalPrepaidAmount",
            amount_due="ram:DuePayableAmount",
        ),
    }
    data["subtotal"] = _subtotal(
        _number(_text(totals, "ram:LineTotalAmount")),
        _number(_text(totals, "ram:ChargeTotalAmount")),
        _number(_text(totals, "ram:TaxBasisTotalAmount")),
        data["discount_total"],
    )
    return data, [
        _cii_line(line)
        for line in trade.findall("ram:IncludedSupplyChainTradeLineItem", NAMESPACES)
    ]


def _cii_line(line: Element) -> dict:
    quantity = _find(line, "ram:SpecifiedLineTradeDelivery/ram:BilledQuantity")
    price = _find(line, "ram:SpecifiedLineTradeAgreement/ram:NetPriceProductTradePrice")
    settlement = _find(line, "ram:SpecifiedLineTradeSettlement")
    return {
        "description": _text(line, "ram:SpecifiedTradeProduct/ram:Name")
        or _text(line, "ram:SpecifiedTradeProduct/ram:Description"),
        "item_code": _text(line, "ram:SpecifiedTradeProduct/ram:SellerAssignedID"),
        "unit": quantity.get("unitCode"),
        "quantity": _number(_text(quantity)),
        "unit_price": _unit_price(price, "ram:ChargeAmount", "ram:BasisQuantity"),
        **_amounts(
            settlement,
            tax_rate="ram:ApplicableTradeTax/ram:RateApplicablePercent",
            tax_amount="ram:ApplicableTradeTax/ram:CalculatedAmount",
            net_amount="ram:SpecifiedTradeSettlementLineMonetarySummation/ram:LineTotalAmount",
        ),
    }
