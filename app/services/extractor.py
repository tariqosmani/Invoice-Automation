"""AI-powered extraction service for supplier invoices."""

from __future__ import annotations

import json
import logging
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, ValidationError

from app.core.llm_client import llm_client

logger = logging.getLogger(__name__)

Confidence = Annotated[FiniteFloat, Field(ge=0, le=1)]


class ExtractedLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str | None = None
    quantity: FiniteFloat | None = None
    unit: str | None = None
    unit_price: FiniteFloat | None = None
    tax_rate: FiniteFloat | None = None
    tax_amount: FiniteFloat | None = None
    discount_amount: FiniteFloat | None = None
    net_amount: FiniteFloat | None = None
    gross_amount: FiniteFloat | None = None
    item_code: str | None = None


class InvoiceExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invoice_number: str | None = None
    invoice_type: Literal["invoice", "credit_note", "proforma", "receipt", "unknown"] | None = None
    issue_date: date | None = None
    due_date: date | None = None
    period_start: date | None = None
    period_end: date | None = None
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")] | None = None
    language: str | None = None
    payment_terms: str | None = None
    po_number: str | None = None
    notes: str | None = None
    vendor_name: str | None = None
    vendor_address: str | None = None
    vendor_tax_id: str | None = None
    vendor_email: str | None = None
    vendor_phone: str | None = None
    vendor_bank_name: str | None = None
    vendor_bank_account: str | None = None
    vendor_bank_iban: str | None = None
    vendor_bank_swift: str | None = None
    customer_name: str | None = None
    customer_address: str | None = None
    customer_tax_id: str | None = None
    subtotal: FiniteFloat | None = None
    tax_total: FiniteFloat | None = None
    discount_total: FiniteFloat | None = None
    grand_total: FiniteFloat | None = None
    amount_due: FiniteFloat | None = None
    amount_paid: FiniteFloat | None = None
    line_items: list[ExtractedLine]
    confidence_scores: dict[str, Confidence] = Field(default_factory=dict)


EXTRACTION_SCHEMA = InvoiceExtraction.model_json_schema()


class InvalidExtractionError(Exception):
    """The model did not produce a usable extraction after one retry."""


def _move_pre_tax_amounts(invoice: InvoiceExtraction) -> None:
    """Models often file a plain "Amount" column as gross. The subtotal shows which it is."""
    lines = invoice.line_items
    if invoice.subtotal is None or any(
        line.net_amount is not None or line.gross_amount is None for line in lines
    ):
        return
    if abs(sum(line.gross_amount for line in lines) - invoice.subtotal) <= 0.01:
        for line in lines:
            line.net_amount, line.gross_amount = line.gross_amount, None


def extract_invoice_data(image_bytes_list: list[bytes]) -> dict[str, Any]:
    """Extract and validate the model's response before mapping it to database fields."""
    logger.info("Extracting invoice data from %d image(s)", len(image_bytes_list))
    for attempt in range(2):
        try:
            raw = llm_client.extract(image_bytes_list, schema=EXTRACTION_SCHEMA)
            parsed = InvoiceExtraction.model_validate(raw)
            break
        except (json.JSONDecodeError, ValidationError):
            if attempt == 1:
                raise InvalidExtractionError("Model returned invalid invoice data twice") from None
            logger.warning("Invalid invoice extraction response. Retrying once.")

    _move_pre_tax_amounts(parsed)

    return {
        "extracted_data": parsed.model_dump(exclude={"line_items", "confidence_scores"}),
        "line_items": [
            {"line_number": number, **item.model_dump()}
            for number, item in enumerate(parsed.line_items, start=1)
        ],
        "confidence_scores": [
            {"field_name": field, "confidence": confidence, "method": "llm"}
            for field, confidence in parsed.confidence_scores.items()
        ],
        "raw_extraction": json.dumps(raw, default=str),
    }
