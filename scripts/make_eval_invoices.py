"""Draw the synthetic invoices used by scripts/evaluate.py. All names and numbers are invented.

Writes tests/eval/invoices/* and tests/eval/truth.json. Needs the Windows Arial and Times fonts;
the output is committed, so it only needs running when the set changes.
"""

from __future__ import annotations

import json
import random
from datetime import date, timedelta
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT = Path(__file__).resolve().parents[1] / "tests" / "eval"
W, H = 1240, 1754  # A4 at 150 dpi

LABELS = {
    "en": [
        "INVOICE",
        "Invoice no",
        "Date",
        "Due date",
        "PO number",
        "Bill to",
        "VAT ID",
        "Description",
        "Qty",
        "Unit price",
        "Amount",
        "Subtotal",
        "VAT",
        "Total",
        "CREDIT NOTE",
    ],
    "de": [
        "RECHNUNG",
        "Rechnungsnr.",
        "Rechnungsdatum",
        "Fällig am",
        "Bestellnr.",
        "Rechnung an",
        "USt-IdNr.",
        "Beschreibung",
        "Menge",
        "Einzelpreis",
        "Betrag",
        "Nettobetrag",
        "MwSt.",
        "Gesamtbetrag",
        "GUTSCHRIFT",
    ],
    "fr": [
        "FACTURE",
        "Facture n°",
        "Date",
        "Échéance",
        "Bon de commande",
        "Facturé à",
        "N° TVA",
        "Désignation",
        "Qté",
        "Prix unitaire",
        "Montant",
        "Total HT",
        "TVA",
        "Total TTC",
        "AVOIR",
    ],
    "es": [
        "FACTURA",
        "Factura n.º",
        "Fecha",
        "Vencimiento",
        "Pedido",
        "Facturar a",
        "NIF",
        "Concepto",
        "Cant.",
        "Precio unitario",
        "Importe",
        "Base imponible",
        "IVA",
        "Total",
        "ABONO",
    ],
}

VENDORS = {
    "en": [
        ("Northwind Paper Ltd", "GB123456789", "GBP", 20),
        ("Blue Harbor Supply Inc", "US-84-1234567", "USD", 0),
        ("Cedar Cloud Hosting LLC", "US-47-7654321", "USD", 8),
        ("Falcon Office Trading", "AE100200300400003", "AED", 5),
    ],
    "de": [
        ("Müller Bürobedarf GmbH", "DE811234567", "EUR", 19),
        ("Alpenwerk Technik AG", "CHE-123.456.789", "CHF", 8),
    ],
    "fr": [
        ("Atelier Lumière SARL", "FR40303265045", "EUR", 20),
        ("Imprimerie Rivière SAS", "FR23334175221", "EUR", 10),
    ],
    "es": [
        ("Suministros Ibéricos S.L.", "ESB12345674", "EUR", 21),
        ("Diseño Océano S.A.", "ESA58818501", "EUR", 21),
    ],
}

ITEMS = {
    "en": [
        "A4 copy paper, box",
        "Toner cartridge black",
        "Cloud server, monthly",
        "Support hours",
        "Desk lamp",
        "USB-C docking station",
        "Courier service",
        "Software licence",
    ],
    "de": [
        "Kopierpapier A4",
        "Tonerkartusche schwarz",
        "Wartungsstunden",
        "Schreibtischlampe",
        "Aktenordner",
        "Versandkosten",
    ],
    "fr": [
        "Papier A4, carton",
        "Cartouche d'encre",
        "Heures de conseil",
        "Lampe de bureau",
        "Impression de brochures",
        "Frais de livraison",
    ],
    "es": [
        "Papel A4, caja",
        "Cartucho de tóner",
        "Horas de diseño",
        "Lámpara de escritorio",
        "Folletos impresos",
        "Gastos de envío",
    ],
}


def money(value: float, lang: str) -> str:
    text = f"{value:,.2f}"
    return text if lang == "en" else text.replace(",", " ").replace(".", ",").replace(" ", ".")


def day(value: date, lang: str) -> str:
    if lang == "en":
        return value.strftime("%d %B %Y")
    return value.strftime("%d.%m.%Y" if lang == "de" else "%d/%m/%Y")


def make_truth(number: int, lang: str, lines: int, credit: bool, rng: random.Random) -> dict:
    vendor, tax_id, currency, rate = rng.choice(VENDORS[lang])
    issued = date(2026, 1, 5) + timedelta(days=rng.randrange(320))
    items = []
    for _ in range(lines):
        quantity = rng.randint(1, 12)
        price = rng.randrange(150, 40000) / 100
        items.append(
            {
                "description": rng.choice(ITEMS[lang]),
                "quantity": quantity,
                "unit_price": price,
                "net_amount": round(quantity * price, 2),
            }
        )
    subtotal = round(sum(i["net_amount"] for i in items), 2)
    tax = round(subtotal * rate / 100, 2)
    return {
        "invoice_number": f"{vendor[:2].upper()}-2026-{1000 + number * 37}",
        "invoice_type": "credit_note" if credit else "invoice",
        "issue_date": issued.isoformat(),
        "due_date": (issued + timedelta(days=rng.choice([14, 30, 45]))).isoformat(),
        "currency": currency,
        "po_number": f"PO-{rng.randrange(10000, 99999)}" if number % 3 else None,
        "vendor_name": vendor,
        "vendor_tax_id": tax_id,
        "vendor_bank_iban": f"DE{rng.randrange(10**19, 10**20)}" if number % 2 else None,
        "customer_name": "Example Buyer Co",
        "subtotal": subtotal,
        "tax_total": tax,
        "grand_total": round(subtotal + tax, 2),
        "tax_rate": rate,
        "line_items": items,
    }


def draw(truth: dict, lang: str, layout: int) -> list[Image.Image]:
    title, no, dated, due, po, to, vat, desc, qty, unit, amount, sub, tax, total, credit = LABELS[
        lang
    ]
    family = "times" if layout == 2 else "arial"
    regular = ImageFont.truetype(f"{family}.ttf", 24)
    bold = ImageFont.truetype(f"{family}bd.ttf", 26)
    big = ImageFont.truetype(f"{family}bd.ttf", 46)
    cur = truth["currency"]
    pages: list[Image.Image] = []

    def page() -> ImageDraw.ImageDraw:
        pages.append(Image.new("RGB", (W, H), "white"))
        return ImageDraw.Draw(pages[-1])

    d = page()
    if layout == 1:  # coloured band, vendor on the right
        d.rectangle((0, 0, W, 190), fill=(30, 60, 110))
    ink = "white" if layout == 1 else "black"
    vx, tx = (700, 70) if layout == 1 else (70, 800)
    d.text(
        (tx, 70), credit if truth["invoice_type"] == "credit_note" else title, font=big, fill=ink
    )
    d.text((vx, 70), truth["vendor_name"], font=bold, fill=ink)
    d.text((vx, 115), f"{vat}: {truth['vendor_tax_id']}", font=regular, fill=ink)

    meta = [
        (no, truth["invoice_number"]),
        (dated, day(date.fromisoformat(truth["issue_date"]), lang)),
        (due, day(date.fromisoformat(truth["due_date"]), lang)),
    ]
    if truth["po_number"]:
        meta.append((po, truth["po_number"]))
    mx = 70 if layout == 2 else 700
    for i, (label, value) in enumerate(meta):
        d.text((mx, 250 + i * 40), f"{label}:", font=regular, fill="black")
        d.text((mx + 240, 250 + i * 40), value, font=bold, fill="black")
    cx = 800 if layout == 2 else 70
    d.text((cx, 250), f"{to}:", font=regular, fill="black")
    d.text((cx, 290), truth["customer_name"], font=bold, fill="black")

    def header(y: int) -> None:
        for x, text in ((70, desc), (660, qty), (790, unit), (1010, amount)):
            d.text((x, y), text, font=bold, fill="black")
        d.line((70, y + 40, W - 70, y + 40), fill="black", width=2)

    header(480)
    y = 540
    for item in truth["line_items"]:
        if y > H - 200:
            d = page()
            header(100)
            y = 160
        d.text((70, y), item["description"], font=regular, fill="black")
        d.text((660, y), str(item["quantity"]), font=regular, fill="black")
        d.text((790, y), money(item["unit_price"], lang), font=regular, fill="black")
        d.text((1010, y), money(item["net_amount"], lang), font=regular, fill="black")
        y += 46
    if y > H - 350:
        d = page()
        y = 100
    d.line((600, y + 10, W - 70, y + 10), fill="black", width=2)
    for i, (label, value, font) in enumerate(
        (
            (sub, truth["subtotal"], regular),
            (f"{tax} {truth['tax_rate']}%", truth["tax_total"], regular),
            (total, truth["grand_total"], bold),
        )
    ):
        d.text((660, y + 40 + i * 45), label, font=font, fill="black")
        d.text((960, y + 40 + i * 45), f"{money(value, lang)} {cur}", font=font, fill="black")
    if truth["vendor_bank_iban"]:
        d.text((70, y + 220), f"IBAN: {truth['vendor_bank_iban']}", font=regular, fill="black")
    return pages


def scan(image: Image.Image, rng: random.Random) -> Image.Image:
    """Make a page look scanned: grey, tilted, blurred and speckled."""
    grey = image.convert("L").rotate(
        rng.uniform(-2.0, 2.0), expand=False, fillcolor=235, resample=Image.Resampling.BICUBIC
    )
    grey = grey.filter(ImageFilter.GaussianBlur(0.7))
    noise = Image.frombytes("L", grey.size, rng.randbytes(grey.width * grey.height))
    return Image.blend(grey, noise, 0.08).convert("RGB")


def main() -> None:
    rng = random.Random(2026)
    folder = OUT / "invoices"
    folder.mkdir(parents=True, exist_ok=True)
    languages = ["en"] * 10 + ["de"] * 4 + ["fr"] * 4 + ["es"] * 4
    truths = {}
    for number, lang in enumerate(languages, start=1):
        lines = 34 if number in (7, 16) else rng.randint(1, 7)
        truth = make_truth(number, lang, lines, number in (9, 18), rng)
        pages = draw(truth, lang, number % 3)
        kind = "scan.jpg" if number in (4, 12, 20) else ["pdf", "png", "pdf"][number % 3]
        if len(pages) > 1:
            kind = "pdf"
        name = f"{number:02d}-{lang}.{kind}"
        if kind == "scan.jpg":
            scan(pages[0], rng).save(folder / name, quality=60)
        elif kind == "pdf":
            pages[0].save(folder / name, save_all=True, append_images=pages[1:], resolution=150)
        else:
            pages[0].save(folder / name, optimize=True)
        truths[name] = truth
    (OUT / "truth.json").write_text(
        json.dumps(truths, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"Wrote {len(truths)} invoices to {folder}")


if __name__ == "__main__":
    main()
