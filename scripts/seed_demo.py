"""Seed synthetic invoices and serve a read-only demo on the loopback interface."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
DEMO_HOST = "127.0.0.1"

# Each row specifies the fixture's purchase order and the invoice to put against it.
BILLS = (
    ("1001", "100", "Demo Paper Supply", "Recycled paper", 8, "12.50", "done"),
    ("1002", "100", "Demo Paper Supply", "Recycled paper", 5, "12.50", "done"),
    ("2001", "200", "Demo Studio Goods", "Packing cartons", 10, "8.00", "needs_review"),
    ("3001", "300", "Demo Fixture Works", "Shelf brackets", 3, "35.00", "needs_review"),
)
ORDERS = (
    ("100", "Demo Paper Supply", "Recycled paper", 30, "12.50", (8, 16)),
    ("200", "Demo Studio Goods", "Packing cartons", 12, "8.00", (4,)),
    ("300", "Demo Fixture Works", "Shelf brackets", 6, "30.00", (6,)),
)


def invoice_pdf(number: str, order: str, vendor: str, item: str, quantity: int, unit_price: str):
    """Create a visible synthetic invoice with an embedded CII payload."""
    from PIL import Image, ImageDraw, ImageFont
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import ArrayObject, NameObject

    total = quantity * Decimal(unit_price)
    image = Image.new("RGB", (960, 1100), "#ffffff")
    canvas = ImageDraw.Draw(image)

    def text(x, y, value, size=24, color="#1e293b"):
        canvas.text((x, y), value, fill=color, font=ImageFont.load_default(size=size))

    canvas.rectangle((0, 0, 960, 260), fill="#153447")
    text(54, 40, "SYNTHETIC DEMO INVOICE", 22, "#b5e4e6")
    text(54, 94, vendor, 45, "#ffffff")
    text(54, 172, f"DEMO-{number}", 31, "#ffffff")
    text(54, 314, "BILL TO", 23, "#526678")
    text(54, 356, "Demo Operations Team", 34)
    text(54, 439, "Issued 01 Dec 2026   |   Due 31 Dec 2026", 24)
    text(54, 479, f"Order DEMO-PO-{order}", 24)
    canvas.rectangle((54, 564, 906, 630), fill="#e6eff3")
    text(74, 583, "Description")
    text(478, 583, "Qty")
    text(600, 583, "Unit price")
    text(784, 583, "Amount")
    text(74, 661, item, 28)
    text(478, 661, str(quantity))
    text(600, 661, f"${unit_price}")
    text(784, 661, f"${total:.2f}")
    canvas.line((54, 737, 906, 737), fill="#b9c9d3", width=2)
    text(54, 788, "Total due", 32)
    text(600, 782, f"USD {total:.2f}", 43)
    text(54, 994, "Fictional transaction for demonstration only", 23, "#526678")

    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<rsm:CrossIndustryInvoice
 xmlns:rsm="urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100"
 xmlns:ram="urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100"
 xmlns:udt="urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100">
 <rsm:ExchangedDocument>
  <ram:ID>DEMO-{number}</ram:ID><ram:TypeCode>380</ram:TypeCode>
  <ram:IssueDateTime>
   <udt:DateTimeString format="102">20261201</udt:DateTimeString>
  </ram:IssueDateTime>
  <ram:IncludedNote><ram:Content>Synthetic demo invoice</ram:Content></ram:IncludedNote>
 </rsm:ExchangedDocument>
 <rsm:SupplyChainTradeTransaction>
  <ram:IncludedSupplyChainTradeLineItem>
   <ram:SpecifiedTradeProduct>
    <ram:SellerAssignedID>DEMO-{order}</ram:SellerAssignedID><ram:Name>{escape(item)}</ram:Name>
   </ram:SpecifiedTradeProduct>
   <ram:SpecifiedLineTradeAgreement><ram:NetPriceProductTradePrice>
    <ram:ChargeAmount>{unit_price}</ram:ChargeAmount>
   </ram:NetPriceProductTradePrice></ram:SpecifiedLineTradeAgreement>
   <ram:SpecifiedLineTradeDelivery>
    <ram:BilledQuantity unitCode="C62">{quantity}</ram:BilledQuantity>
   </ram:SpecifiedLineTradeDelivery>
   <ram:SpecifiedLineTradeSettlement>
    <ram:ApplicableTradeTax><ram:RateApplicablePercent>0</ram:RateApplicablePercent></ram:ApplicableTradeTax>
    <ram:SpecifiedTradeSettlementLineMonetarySummation>
     <ram:LineTotalAmount>{total:.2f}</ram:LineTotalAmount>
    </ram:SpecifiedTradeSettlementLineMonetarySummation>
   </ram:SpecifiedLineTradeSettlement>
  </ram:IncludedSupplyChainTradeLineItem>
  <ram:ApplicableHeaderTradeAgreement>
   <ram:SellerTradeParty><ram:Name>{escape(vendor)}</ram:Name></ram:SellerTradeParty>
   <ram:BuyerTradeParty><ram:Name>Demo Operations Team</ram:Name></ram:BuyerTradeParty>
   <ram:BuyerOrderReferencedDocument>
    <ram:IssuerAssignedID>DEMO-PO-{order}</ram:IssuerAssignedID>
   </ram:BuyerOrderReferencedDocument>
  </ram:ApplicableHeaderTradeAgreement>
  <ram:ApplicableHeaderTradeSettlement>
   <ram:InvoiceCurrencyCode>USD</ram:InvoiceCurrencyCode>
   <ram:SpecifiedTradePaymentTerms>
    <ram:Description>Net 30</ram:Description>
    <ram:DueDateDateTime>
     <udt:DateTimeString format="102">20261231</udt:DateTimeString>
    </ram:DueDateDateTime>
   </ram:SpecifiedTradePaymentTerms>
   <ram:SpecifiedTradeSettlementHeaderMonetarySummation>
    <ram:LineTotalAmount>{total:.2f}</ram:LineTotalAmount>
    <ram:TaxTotalAmount currencyID="USD">0.00</ram:TaxTotalAmount>
    <ram:GrandTotalAmount>{total:.2f}</ram:GrandTotalAmount>
    <ram:DuePayableAmount>{total:.2f}</ram:DuePayableAmount>
   </ram:SpecifiedTradeSettlementHeaderMonetarySummation>
  </ram:ApplicableHeaderTradeSettlement>
 </rsm:SupplyChainTradeTransaction>
</rsm:CrossIndustryInvoice>"""
    visual = BytesIO()
    image.save(visual, "PDF", resolution=144)
    writer = PdfWriter(clone_from=PdfReader(visual))
    writer.pdf_header = "%PDF-1.7"
    attachment = writer.add_attachment("factur-x.xml", xml.encode())
    attachment.associated_file_relationship = NameObject("/Alternative")
    attachment.subtype = NameObject("/text/xml")
    names = writer.root_object["/Names"]["/EmbeddedFiles"]["/Names"]
    writer.root_object[NameObject("/AF")] = ArrayObject([names[1]])
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


async def seed() -> None:
    from datetime import date

    from app.database import async_session_factory, init_db
    from app.models.goods_receipt import GoodsReceipt
    from app.models.purchase_order import PurchaseOrder
    from app.models.vendor import Vendor
    from app.services.ingestion import create_invoice_record
    from app.workers.invoice_worker import _run_pipeline

    await init_db()
    async with async_session_factory() as db:
        for number, vendor, item, quantity, unit_price, deliveries in ORDERS:
            po = PurchaseOrder(
                po_number=f"DEMO-PO-{number}",
                vendor_name=vendor,
                requires_receipt=True,
                line_items=json.dumps(
                    [
                        {
                            "description": item,
                            "item_code": f"DEMO-{number}",
                            "quantity": quantity,
                            "unit_price": unit_price,
                            "unit": "C62",
                        }
                    ]
                ),
            )
            db.add_all([po, Vendor(canonical_name=vendor, is_approved=True)])
            await db.flush()
            for index, delivered in enumerate(deliveries, 1):
                db.add(
                    GoodsReceipt(
                        po_id=po.id,
                        receipt_number=f"DEMO-GR-{number}-{index}",
                        received_on=date(2026, 12, 1),
                        lines=[{"po_line_number": 1, "quantity": str(delivered)}],
                    )
                )
        await db.commit()

    async def process(filename: str, content: bytes, expected: str) -> None:
        async with async_session_factory() as db:
            invoice = await create_invoice_record(db, filename, content)
            await db.commit()
        outcome = await _run_pipeline(str(invoice.id))
        if outcome["status"] != expected:
            raise RuntimeError(f"Unexpected result for {filename}: {outcome}")

    files = {}
    for *fields, expected in BILLS:
        name = f"DEMO-{fields[0]}.pdf"
        files[name] = invoice_pdf(*fields)
        await process(name, files[name], expected)
    await process("DEMO-1001-copy.pdf", files["DEMO-1001.pdf"], "needs_review")


def demo_app():
    from fastapi import APIRouter, FastAPI
    from fastapi.middleware.trustedhost import TrustedHostMiddleware
    from fastapi.responses import HTMLResponse, RedirectResponse
    from fastapi.staticfiles import StaticFiles

    from app.core.auth import get_api_key
    from app.routers.invoices import router as invoices

    api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    api.add_middleware(TrustedHostMiddleware, allowed_hosts=[DEMO_HOST, "localhost"])
    read_only = APIRouter()
    paths = {"", "/stats", "/{invoice_id}", "/{invoice_id}/pages", "/{invoice_id}/log"}
    read_only.routes.extend(
        route
        for route in invoices.routes
        if route.methods == {"GET"} and route.path.removeprefix(invoices.prefix) in paths
    )
    api.include_router(read_only)

    async def demo_access() -> None:
        pass

    api.dependency_overrides[get_api_key] = demo_access
    static = ROOT / "app" / "static"
    api.mount("/static", StaticFiles(directory=static), name="static")

    @api.get("/")
    async def root():
        return RedirectResponse("/review")

    @api.get("/review")
    async def review():
        html = (static / "review.html").read_text(encoding="utf-8")
        return HTMLResponse(
            html.replace("<body>", "<body data-demo>", 1),
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": (
                    "default-src 'self'; img-src data:; style-src 'unsafe-inline'; "
                    "frame-ancestors 'none'; script-src 'self'"
                ),
            },
        )

    return api


async def run(seed_only: bool, port: int) -> None:
    import uvicorn

    from app.core.llm_client import llm_client
    from app.database import close_db

    try:
        with patch.object(
            llm_client, "extract", side_effect=RuntimeError("Model calls are disabled in the demo")
        ):
            await seed()
        print(
            "Seeded five synthetic invoices, three purchase orders and four receipts.", flush=True
        )
        if not seed_only:
            print(f"Open http://{DEMO_HOST}:{port}/review", flush=True)
            await uvicorn.Server(
                uvicorn.Config(demo_app(), host=DEMO_HOST, port=port, access_log=False)
            ).serve()
    finally:
        await close_db()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--seed-only", action="store_true", help="Create the demo without serving it."
    )
    parser.add_argument("--port", type=int, default=8765, help="Port on 127.0.0.1 (default 8765).")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")

    folder = Path(tempfile.mkdtemp(prefix="invoice-demo-"))
    sys.path.insert(0, str(ROOT))
    os.chdir(folder)  # Settings resolve .env from the new, empty directory.
    system = {
        name: os.environ[name]
        for name in ("SYSTEMROOT", "WINDIR", "PATH", "TMP", "TEMP")
        if name in os.environ
    }
    config = {
        **system,
        "DATABASE_URL": "sqlite+aiosqlite:///demo.db",
        "STORAGE_BACKEND": "local",
        "STORAGE_PATH": "documents",
        "RUN_PIPELINE_INLINE": "true",
        "LLM_PROVIDER": "custom",
        "CUSTOM_API_BASE": "http://127.0.0.1:1",
        "CONFIDENCE_THRESHOLD": "0.70",
        "APPROVAL_THRESHOLD": "10000",
        "XERO_ENABLED": "false",
        "AIRTABLE_SYNC_ENABLED": "false",
        "LOG_LEVEL": "WARNING",
    }
    if args.seed_only:
        print(f"Synthetic demo data: {folder}", flush=True)
    with patch.dict(os.environ, config, clear=True):
        asyncio.run(run(args.seed_only, args.port))


if __name__ == "__main__":
    main()
