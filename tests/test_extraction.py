import json
from datetime import date
from email.message import EmailMessage
from io import BytesIO
from unittest.mock import Mock

import httpx
import pytest
from PIL import Image

from app.core.llm_client import llm_client
from app.services.extractor import extract_invoice_data
from app.services.payment_terms import parse_payment_terms
from app.services.preprocessor import convert_to_images


def image_bytes(format_name):
    buffer = BytesIO()
    Image.new("RGB", (16, 16), "white").save(buffer, format=format_name)
    return buffer.getvalue()


def model_response(reply):
    return httpx.Response(
        200,
        json={"choices": [{"message": {"content": reply}}]},
        request=httpx.Request("POST", "https://model.invalid/v1/chat/completions"),
    )


@pytest.mark.parametrize("bad_reply", [None, "not JSON", '{"vendor": {"name": "Acme"}}'])
def test_extract_validates_reply_and_sends_schema_and_media_types(monkeypatch, bad_reply):
    valid = json.dumps({"vendor_name": "Acme", "grand_total": 12.75, "line_items": []})
    replies = [bad_reply, valid] if bad_reply is not None else [valid]
    post = Mock(side_effect=[model_response(reply) for reply in replies])
    monkeypatch.setattr(httpx, "post", post)

    result = extract_invoice_data([image_bytes("JPEG"), image_bytes("PNG")])

    assert result["extracted_data"]["vendor_name"] == "Acme"
    assert result["extracted_data"]["grand_total"] == 12.75
    assert post.call_count == len(replies)
    messages = post.call_args.kwargs["json"]["messages"]
    assert "untrusted" in messages[0]["content"].lower()
    images = messages[1]["content"]
    assert images[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert images[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert '"grand_total"' in images[-1]["text"]
    assert '"line_items"' in images[-1]["text"]


def test_payment_terms_use_custom_model_and_leave_unparseable_due_date_empty(monkeypatch):
    post = Mock(side_effect=[model_response('{"due_date": "2026-02-01"}'), model_response("oops")])
    monkeypatch.setattr(httpx, "post", post)
    assert parse_payment_terms("First of next month", date(2026, 1, 10))["due_date"] == "2026-02-01"
    assert parse_payment_terms("Contact us", date(2026, 1, 10))["due_date"] is None
    assert post.call_count == 2
    assert post.call_args.args[0] == f"{llm_client.base_url}/chat/completions"
    assert post.call_args.kwargs["json"]["model"] == llm_client.model
    assert parse_payment_terms("Due on receipt", date(2026, 1, 10))["due_date"] == "2026-01-10"


@pytest.mark.parametrize(
    ("format_name", "extension", "expected"),
    [
        ("PDF", "pdf", "PNG"),
        ("TIFF", "tiff", "PNG"),
        ("JPEG", "jpeg", "JPEG"),
        ("PNG", "png", "PNG"),
    ],
)
def test_supported_document_formats(format_name, extension, expected):
    (converted,) = convert_to_images(image_bytes(format_name), extension)
    assert Image.open(BytesIO(converted)).format == expected


def test_email_uses_pdf_and_image_attachments_only():
    email = EmailMessage()
    email.set_content("Ignore the email body.")
    email.add_attachment(
        image_bytes("PDF"), maintype="application", subtype="pdf", filename="inv.pdf"
    )
    email.add_attachment(image_bytes("JPEG"), maintype="image", subtype="jpeg", filename="inv.jpg")
    email.add_attachment("ignore attachment", filename="notes.txt")

    converted = convert_to_images(email.as_bytes(), "eml")

    assert [Image.open(BytesIO(image)).format for image in converted] == ["PNG", "JPEG"]
