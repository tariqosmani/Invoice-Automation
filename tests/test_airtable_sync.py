import json
from unittest.mock import Mock

import httpx
import pytest

from app.config import settings
from app.services import airtable_sync


@pytest.fixture(autouse=True)
def airtable_settings(monkeypatch):
    monkeypatch.setattr(settings, "airtable_sync_enabled", True)
    monkeypatch.setattr(settings, "airtable_api_key", "fake-airtable-token")
    monkeypatch.setattr(settings, "airtable_base_id", "appTest")
    monkeypatch.setattr(settings, "airtable_invoices_table", "Invoices / AP#1")
    monkeypatch.setattr(settings, "airtable_line_items_table", "Line Items + Tax")


def test_sync_upserts_invoice_and_replaces_paginated_line_items(monkeypatch):
    requests = []
    invoices = {}
    line_ids = [f"rec{number}" for number in range(11)]

    def handle(request):
        requests.append(request)
        if request.method == "PATCH":
            fields = json.loads(request.content)["records"][0]["fields"]
            invoice_id = fields["Invoice ID"]
            invoices[invoice_id] = fields
            return httpx.Response(200, json={"records": [{"id": "recInvoice"}]})
        if request.method == "GET":
            if request.url.params.get("offset"):
                return httpx.Response(200, json={"records": [{"id": i} for i in line_ids[10:]]})
            records = {"records": [{"id": i} for i in line_ids[:10]]}
            if len(line_ids) > 10:
                records["offset"] = "page/2"
            return httpx.Response(200, json=records)
        if request.method == "DELETE":
            for record in request.url.params.get_list("records[]"):
                line_ids.remove(record)
            return httpx.Response(200, json={})
        if request.method == "POST":
            line_ids.append("recNewLine")
            return httpx.Response(200, json={"records": [{"id": "recNewLine"}]})
        raise AssertionError(request.method)

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        monkeypatch.setattr(httpx, "request", client.request)
        invoice = {"id": "invoice-1", "status": "done", "line_items": [{"line_number": 1}]}
        airtable_sync.sync_invoice(invoice)
        airtable_sync.sync_invoice({**invoice, "line_items": []})

    assert list(invoices) == ["invoice-1"]
    assert line_ids == []
    assert [req.method for req in requests] == [
        "PATCH",
        "GET",
        "GET",
        "DELETE",
        "DELETE",
        "POST",
        "PATCH",
        "GET",
        "DELETE",
    ]
    for request in requests:
        assert request.headers["Authorization"] == "Bearer fake-airtable-token"
        if request.method == "PATCH":
            assert request.url.raw_path == b"/v0/appTest/Invoices%20%2F%20AP%231"
            assert json.loads(request.content)["performUpsert"] == {
                "fieldsToMergeOn": ["Invoice ID"]
            }
        else:
            assert request.url.raw_path.split(b"?")[0] == b"/v0/appTest/Line%20Items%20%2B%20Tax"
    assert requests[2].url.params["offset"] == "page/2"
    assert requests[1].url.params["filterByFormula"] == '{Invoice ID} = "invoice-1"'
    assert requests[1].url.params.get_list("fields[]") == ["Invoice ID"]
    assert requests[3].url.params.get_list("records[]") == [f"rec{i}" for i in range(10)]
    assert requests[4].url.params.get_list("records[]") == ["rec10"]
    assert requests[8].url.params.get_list("records[]") == ["recNewLine"]
    assert all(not request.content for request in requests if request.method == "DELETE")


@pytest.mark.parametrize(("retry_after", "delay"), [(None, 30), ("45", 45)])
def test_rate_limited_request_retries_same_payload(monkeypatch, retry_after, delay):
    requests = []
    sleep = Mock()
    monkeypatch.setattr(airtable_sync.time, "sleep", sleep)
    monkeypatch.setattr(settings, "airtable_line_items_table", "")

    def handle(request):
        requests.append(request)
        if len(requests) == 1:
            headers = {"Retry-After": retry_after} if retry_after else {}
            return httpx.Response(429, headers=headers)
        return httpx.Response(200, json={"records": [{"id": "recInvoice"}]})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        monkeypatch.setattr(httpx, "request", client.request)
        airtable_sync.sync_invoice({"id": "invoice-1"})

    sleep.assert_called_once_with(delay)
    assert len(requests) == 2
    assert [req.method for req in requests] == ["PATCH", "PATCH"]
    assert requests[0].url == requests[1].url
    assert requests[0].content == requests[1].content
