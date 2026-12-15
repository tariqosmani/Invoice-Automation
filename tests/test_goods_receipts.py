import asyncio
from decimal import Decimal
from unittest.mock import Mock
from uuid import UUID

from app.config import settings
from app.core.llm_client import llm_client
from app.database import async_session_factory
from app.models.extracted_data import ExtractedData
from app.models.goods_receipt import ReceiptMatch
from app.models.invoice import Invoice
from app.models.line_item import LineItem
from app.services.po_matching import match_purchase_order

ORDERS = "/api/v1/purchase-orders"
INVOICES = "/api/v1/invoices"


async def order(client, *, requires_receipt=True):
    result = await client.post(
        ORDERS,
        json={
            "po_number": "PO-RECEIPT",
            "vendor_name": "Example Supply",
            "currency": "USD",
            "requires_receipt": requires_receipt,
            "line_items": [
                {"description": "Paper", "item_code": "PAPER", "quantity": 20, "unit_price": 10}
            ],
        },
    )
    assert result.status_code == 201
    return f"{ORDERS}/{result.json()['id']}/receipts"


async def receipt(client, path, number, quantity, *, line=1):
    return await client.post(
        path,
        json={
            "receipt_number": number,
            "received_on": "2025-10-01",
            "lines": [{"po_line_number": line, "quantity": str(quantity)}],
        },
    )


async def invoice(client, monkeypatch, number, quantity, price=10):
    monkeypatch.setattr(settings, "run_pipeline_inline", True)
    monkeypatch.setattr(settings, "approval_threshold", 1000)
    monkeypatch.setattr(
        llm_client,
        "extract",
        Mock(
            return_value={
                "invoice_number": number,
                "vendor_name": "Example Supply",
                "po_number": "PO-RECEIPT",
                "currency": "USD",
                "subtotal": quantity * price,
                "grand_total": quantity * price,
                "line_items": [
                    {
                        "description": "Paper",
                        "item_code": "PAPER",
                        "quantity": quantity,
                        "unit_price": price,
                        "net_amount": quantity * price,
                    }
                ],
            }
        ),
    )
    response = await client.post(
        f"{INVOICES}/upload",
        files={"file": (f"{number}.png", number.encode(), "image/png")},
    )
    assert response.status_code == 201
    return f"{INVOICES}/{response.json()['id']}"


async def test_receipt_entries_use_po_lines_and_can_be_retried(client):
    path = await order(client, requires_receipt=False)
    assert (await receipt(client, path, "GR-1", 3, line=2)).status_code == 422
    assert (await receipt(client, path, "GR-1", -3)).status_code == 422
    first = await receipt(client, path, "GR-1", "3.00")
    again = await receipt(client, path, "GR-1", 3)
    assert first.status_code == again.status_code == 201
    assert first.json()["id"] == again.json()["id"]
    assert (await receipt(client, path, "GR-1", 4)).status_code == 409
    assert len((await client.get(path)).json()) == 1
    assert (await client.get(path.removesuffix("/receipts"))).json()["requires_receipt"]


async def test_partial_receipts_hold_then_release_and_appear_in_dashboard(client, monkeypatch):
    path = await order(client)
    assert (await receipt(client, path, "GR-1", 3)).status_code == 201
    bill = await invoice(client, monkeypatch, "BILL-1", 5)
    detail = (await client.get(bill)).json()
    assert detail["status"] == "needs_review"
    assert detail["approval_status"] == "pending_approval"
    assert detail["receipt_match"]["status"] == "awaiting_receipt"
    assert "3 received" in detail["receipt_match"]["issues"][0]["reason"]
    assert (await client.post(bill + "/approve")).status_code == 409
    assert (await client.patch(bill + "/review", json={"corrections": []})).json()[
        "status"
    ] == "needs_review"

    stats = (await client.get(INVOICES + "/stats")).json()["operations"]
    assert stats["receipt_match_counts"] == {"awaiting_receipt": 1}
    assert {"reason": "receipt_awaiting_receipt", "count": 1} in stats["hold_reasons"]

    assert (await receipt(client, path, "GR-2", 6)).status_code == 201
    assert (await client.patch(bill + "/review", json={"corrections": []})).json()[
        "status"
    ] == "done"
    result = (await client.get(bill)).json()["receipt_match"]
    assert result["status"] == "matched"
    assert result["receipts"] == ["GR-1", "GR-2"]
    assert Decimal(result["lines"][0]["received_quantity"]) == 9
    assert (await client.get(INVOICES + "/stats")).json()["operations"]["receipt_match_counts"] == {
        "matched": 1
    }


async def test_cumulative_billing_and_price_tolerances(client, monkeypatch):
    monkeypatch.setattr(settings, "po_quantity_tolerance_pct", Decimal(10))
    monkeypatch.setattr(settings, "po_price_tolerance_pct", Decimal(2))
    path = await order(client)
    assert (await receipt(client, path, "GR-1", 10)).status_code == 201
    first = await invoice(client, monkeypatch, "BILL-1", 6, 10.2)
    assert (await client.get(first)).json()["receipt_match"]["status"] == "matched"
    second = await invoice(client, monkeypatch, "BILL-2", 5)
    assert (await client.get(second)).json()["receipt_match"]["status"] == "matched"
    await client.post(second + "/reprocess")
    result = (await client.get(second)).json()["receipt_match"]
    assert result["status"] == "matched"
    assert Decimal(result["lines"][0]["previously_billed"]) == 6

    third = await invoice(client, monkeypatch, "BILL-3", 2, 10.3)
    detail = (await client.get(third)).json()
    assert detail["status"] == "needs_review"
    result = detail["receipt_match"]
    assert result["status"] == "mismatch"
    assert Decimal(result["lines"][0]["previously_billed"]) == 11
    assert {issue["code"] for issue in result["issues"]} == {"receipt_quantity", "price_variance"}


async def test_goods_invoice_requires_receipt_even_inside_quantity_tolerance(client, monkeypatch):
    monkeypatch.setattr(settings, "po_quantity_tolerance_pct", Decimal(100))
    await order(client)
    bill = await invoice(client, monkeypatch, "BILL-1", 1)
    assert (await client.get(bill)).json()["receipt_match"]["status"] == "awaiting_receipt"


async def test_matching_retry_preserves_posted_receipt_allocation(client, db_session, monkeypatch):
    path = await order(client)
    assert (await receipt(client, path, "GR-1", 5)).status_code == 201
    bill = await invoice(client, monkeypatch, "POSTED", 5)
    invoice_id = UUID(bill.rsplit("/", 1)[1])
    saved = await db_session.get(Invoice, invoice_id)
    saved.xero_invoice_id = "fake-posted-bill"
    await db_session.commit()

    async with async_session_factory() as db:
        await match_purchase_order(str(invoice_id), db)
        match = await db.get(ReceiptMatch, invoice_id)
        assert match.status == "matched"
        assert Decimal(match.lines[0]["invoice_quantity"]) == 5


async def test_concurrent_invoices_cannot_both_reserve_the_same_receipt(client, db_session):
    path = await order(client)
    assert (await receipt(client, path, "GR-1", 5)).status_code == 201
    invoices = [
        Invoice(
            file_path=number,
            file_type="png",
            file_size=1,
            original_filename=number,
            extracted_data=ExtractedData(
                invoice_number=number,
                vendor_name="Example Supply",
                currency="USD",
                po_number="PO-RECEIPT",
            ),
            line_items=[LineItem(line_number=1, item_code="PAPER", quantity=5, unit_price=10)],
        )
        for number in ("CONCURRENT-1", "CONCURRENT-2")
    ]
    db_session.add_all(invoices)
    await db_session.commit()

    async def match(invoice_id):
        async with async_session_factory() as db:
            result = await match_purchase_order(invoice_id, db)
            await db.commit()
            return result["receipt_match_status"]

    assert sorted(await asyncio.gather(*(match(str(bill.id)) for bill in invoices))) == [
        "awaiting_receipt",
        "matched",
    ]
