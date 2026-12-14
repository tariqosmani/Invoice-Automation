"""Airtable sync service — push invoice data to Airtable tables."""

from __future__ import annotations

import json
import logging
import time
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Optional
from urllib.parse import quote
from uuid import UUID

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

AIRTABLE_API_URL = "https://api.airtable.com/v0"
BATCH_SIZE = 10
RATE_LIMIT_PAUSE = 30
MAX_RATE_LIMIT_RETRIES = 2


def _fmt(val: Any) -> Any:
    """Format a value for Airtable field storage."""
    if val is None:
        return None
    if isinstance(val, (Decimal, float)):
        return float(val)
    if isinstance(val, (date, datetime)):
        return val.isoformat()
    if isinstance(val, UUID):
        return str(val)
    return val


def _build_invoice_record(
    invoice: dict, extracted_data: Optional[dict], line_items: list[dict]
) -> dict:
    """Build a single Airtable record from invoice + extracted data."""
    ed = extracted_data or {}
    fields: dict[str, Any] = {
        # Identity
        "Invoice ID": str(invoice.get("id", "")),
        "Status": invoice.get("status", ""),
        "Source": invoice.get("source", ""),
        "Filename": invoice.get("original_filename", ""),
        "File Type": invoice.get("file_type", ""),
        # Vendor
        "Vendor Name": _fmt(ed.get("vendor_name")),
        "Vendor Address": _fmt(ed.get("vendor_address")),
        "Vendor Tax ID": _fmt(ed.get("vendor_tax_id")),
        "Vendor Email": _fmt(ed.get("vendor_email")),
        "Vendor Phone": _fmt(ed.get("vendor_phone")),
        "Vendor Bank Name": _fmt(ed.get("vendor_bank_name")),
        "Vendor Bank IBAN": _fmt(ed.get("vendor_bank_iban")),
        "Vendor Bank SWIFT": _fmt(ed.get("vendor_bank_swift")),
        # Customer
        "Customer Name": _fmt(ed.get("customer_name")),
        "Customer Address": _fmt(ed.get("customer_address")),
        "Customer Tax ID": _fmt(ed.get("customer_tax_id")),
        # Invoice details
        "Invoice Number": _fmt(ed.get("invoice_number")),
        "Invoice Type": _fmt(ed.get("invoice_type")),
        "Issue Date": _fmt(ed.get("issue_date")),
        "Due Date": _fmt(ed.get("due_date")),
        "Currency": _fmt(ed.get("currency")),
        "PO Number": _fmt(ed.get("po_number")),
        "Payment Terms": _fmt(ed.get("payment_terms")),
        # Totals
        "Subtotal": _fmt(ed.get("subtotal")),
        "Tax Total": _fmt(ed.get("tax_total")),
        "Discount Total": _fmt(ed.get("discount_total")),
        "Grand Total": _fmt(ed.get("grand_total")),
        "Amount Due": _fmt(ed.get("amount_due")),
        "Amount Paid": _fmt(ed.get("amount_paid")),
        # Processing
        "Confidence Score": _fmt(invoice.get("confidence_score")),
        "Needs Review": invoice.get("needs_review", False),
        "Is Duplicate": invoice.get("is_duplicate", False),
        "Error Message": _fmt(invoice.get("error_message")),
        "Processed At": _fmt(invoice.get("processed_at")),
        "Created At": _fmt(invoice.get("created_at")),
    }

    # Count line items
    fields["Line Items Count"] = len(line_items)

    return {"fields": fields}


def _build_line_item_records(invoice_id: str, line_items: list[dict]) -> list[dict]:
    """Build Airtable records for each line item."""
    records = []
    for item in line_items:
        fields: dict[str, Any] = {
            "Invoice ID": invoice_id,
            "Line Number": item.get("line_number"),
            "Description": _fmt(item.get("description")),
            "Quantity": _fmt(item.get("quantity")),
            "Unit": _fmt(item.get("unit")),
            "Unit Price": _fmt(item.get("unit_price")),
            "Tax Rate": _fmt(item.get("tax_rate")),
            "Tax Amount": _fmt(item.get("tax_amount")),
            "Discount Amount": _fmt(item.get("discount_amount")),
            "Net Amount": _fmt(item.get("net_amount")),
            "Gross Amount": _fmt(item.get("gross_amount")),
            "Item Code": _fmt(item.get("item_code")),
        }
        records.append({"fields": fields})
    return records


def _headers() -> dict[str, str]:
    """Build Airtable API headers."""
    return {
        "Authorization": f"Bearer {settings.airtable_api_key}",
        "Content-Type": "application/json",
    }


def _table_url(table_name: str) -> str:
    """Build Airtable table endpoint URL."""
    base_id = settings.airtable_base_id
    return f"{AIRTABLE_API_URL}/{base_id}/{quote(table_name, safe='')}"


def _request(method: str, url: str, **kwargs: Any) -> httpx.Response:
    """Retry rate-limited calls without retrying other HTTP errors."""
    for attempt in range(MAX_RATE_LIMIT_RETRIES + 1):
        response = httpx.request(method, url, headers=_headers(), timeout=15.0, **kwargs)
        if response.status_code != 429 or attempt == MAX_RATE_LIMIT_RETRIES:
            break
        retry_after = response.headers.get("Retry-After", "").strip()
        delay = (
            max(RATE_LIMIT_PAUSE, int(retry_after))
            if retry_after.isascii() and retry_after.isdecimal()
            else RATE_LIMIT_PAUSE
        )
        time.sleep(delay)
    response.raise_for_status()
    return response


def _upsert_invoice_record(invoice_record: dict) -> Optional[dict]:
    """Use Airtable's upsert to match on the stable invoice ID in one request."""
    invoice_id = invoice_record["fields"]["Invoice ID"]
    table_url = _table_url(settings.airtable_invoices_table)
    try:
        response = _request(
            "PATCH",
            table_url,
            json={
                "performUpsert": {"fieldsToMergeOn": ["Invoice ID"]},
                "records": [invoice_record],
            },
        )
        result = response.json()
        logger.info("Airtable: upserted invoice %s", invoice_id)
        return result
    except Exception as exc:
        logger.warning("Airtable write failed for invoice %s: %s", invoice_id, exc)
        return None


def _sync_line_items(invoice_id: str, line_items: list[dict]) -> None:
    """Replace the line items for this invoice in Airtable."""
    table_name = settings.airtable_line_items_table
    if not table_name:
        return

    table_url = _table_url(table_name)
    params = {
        "filterByFormula": f"{{Invoice ID}} = {json.dumps(invoice_id)}",
        "fields[]": "Invoice ID",
        "pageSize": 100,
    }
    record_ids = []
    try:
        # Read every page before deleting so offsets are stable during pagination.
        while True:
            page = _request("GET", table_url, params=params).json()
            record_ids.extend(record["id"] for record in page["records"])
            offset = page.get("offset")
            if not offset:
                break
            params["offset"] = offset

        for start in range(0, len(record_ids), BATCH_SIZE):
            batch = record_ids[start : start + BATCH_SIZE]
            _request("DELETE", table_url, params=[("records[]", record_id) for record_id in batch])
    except Exception as exc:
        logger.warning("Airtable: failed to clear line items for %s: %s", invoice_id, exc)
        return

    try:
        records = _build_line_item_records(invoice_id, line_items)
        for start in range(0, len(records), BATCH_SIZE):
            _request("POST", table_url, json={"records": records[start : start + BATCH_SIZE]})
        logger.info("Airtable: synced %d line items for invoice %s", len(line_items), invoice_id)
    except Exception as exc:
        logger.warning("Airtable: failed to insert line items for %s: %s", invoice_id, exc)


def sync_invoice(invoice: dict) -> None:
    """Push invoice data to Airtable.

    This is the main entry point called after pipeline completion.
    Takes a dict representation of the invoice with extracted_data and line_items.
    """
    if not settings.airtable_sync_enabled:
        return

    if not settings.airtable_api_key or not settings.airtable_base_id:
        logger.warning("Airtable sync enabled but API key or Base ID not configured")
        return

    extracted_data = invoice.get("extracted_data")
    line_items = invoice.get("line_items", [])
    invoice_id = str(invoice["id"])

    # Build and upsert the main invoice record
    invoice_record = _build_invoice_record(invoice, extracted_data, line_items)
    result = _upsert_invoice_record(invoice_record)
    if not result:
        return

    # Sync line items to separate table
    _sync_line_items(invoice_id, line_items)
