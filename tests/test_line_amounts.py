from unittest.mock import patch

from app.services.extractor import extract_invoice_data


def _lines(subtotal: float, **amounts) -> list[dict]:
    reply = {
        "subtotal": subtotal,
        "line_items": [{"description": d, **amounts} for d in ("a", "b")],
    }
    with patch("app.services.extractor.llm_client.extract", return_value=reply):
        return extract_invoice_data([b"image"])["line_items"]


def test_pre_tax_amount_in_the_wrong_field_is_moved():
    for line in _lines(20.0, gross_amount=10.0):
        assert (line["net_amount"], line["gross_amount"]) == (10.0, None)


def test_tax_inclusive_amount_stays():
    for line in _lines(20.0, gross_amount=11.9):
        assert (line["net_amount"], line["gross_amount"]) == (None, 11.9)
