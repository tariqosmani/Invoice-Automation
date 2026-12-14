"""Operations numbers on the stats endpoint. Formulas: docs/DASHBOARD.md."""

from datetime import datetime, timedelta
from unittest.mock import patch

import httpx
import pytest
from sqlalchemy import select

from app.config import settings
from app.core.llm_client import llm_client, usage_log
from app.models.ai_usage import AIUsage
from app.models.invoice import ApprovalStatus, Invoice, InvoiceStatus, POMatchStatus
from app.models.processing_log import ProcessingLog
from app.models.risk import RiskFlag
from app.services.dashboard import record_ai_usage

RECEIVED = datetime(2026, 12, 1, 9, 0, 0)


async def _invoice(db, status=InvoiceStatus.done, approval=ApprovalStatus.pending_approval, **more):
    invoice = Invoice(
        file_path="x.png",
        original_filename="x.png",
        file_type="png",
        file_size=1,
        status=status,
        approval_status=approval,
        created_at=RECEIVED,
        **more,
    )
    db.add(invoice)
    await db.flush()
    return invoice


def _log(db, invoice, step, status, hours=1):
    db.add(
        ProcessingLog(
            invoice_id=invoice.id,
            step=step,
            status=status,
            created_at=RECEIVED + timedelta(hours=hours),
        )
    )


async def _operations(client) -> dict:
    return (await client.get("/api/v1/invoices/stats")).json()["operations"]


async def test_no_invoices_gives_unknown_not_zero(client):
    ops = await _operations(client)
    assert ops["finished"] == 0
    for name in (
        "touchless_rate",
        "exception_rate",
        "avg_hours_to_approval",
        "avg_tokens",
        "avg_cost_usd",
    ):
        assert ops[name] is None


async def test_rates_hold_reasons_and_approval_time(client, db_session):
    auto = await _invoice(db_session, approval=ApprovalStatus.auto_approved)
    _log(db_session, auto, "approval", "auto_approved", hours=1)

    by_person = await _invoice(db_session, approval=ApprovalStatus.approved)
    _log(db_session, by_person, "approval", "approved", hours=5)

    flagged = await _invoice(db_session, InvoiceStatus.needs_review)
    for code in ("totals", "same_number", "same_number"):
        db_session.add(RiskFlag(invoice_id=flagged.id, code=code, key=code, reason="r"))

    await _invoice(
        db_session, InvoiceStatus.needs_review, po_match_status=POMatchStatus.discrepancy
    )
    await _invoice(db_session, InvoiceStatus.needs_review)
    await _invoice(db_session, InvoiceStatus.failed)

    # Held once, cleared and reviewed: still an exception, no longer on hold.
    cleared = await _invoice(db_session)
    db_session.add(
        RiskFlag(invoice_id=cleared.id, code="totals", key="k", reason="r", cleared_at=RECEIVED)
    )
    await _invoice(db_session, InvoiceStatus.pending)  # not finished, not counted
    await db_session.commit()

    ops = await _operations(client)
    assert ops["finished"] == 7
    assert ops["touchless_rate"] == pytest.approx(1 / 7)
    assert ops["exception_rate"] == pytest.approx(5 / 7)
    assert ops["held"] == 4
    assert {item["reason"]: item["count"] for item in ops["hold_reasons"]} == {
        "same_number": 1,
        "totals": 1,
        "po_mismatch": 1,
        "checks_or_low_confidence": 1,
        "processing_failed": 1,
    }
    assert ops["approval_count"] == 2
    assert ops["avg_hours_to_approval"] == pytest.approx(3.0)


async def test_auto_approval_before_a_review_counts_until_the_review(client, db_session):
    invoice = await _invoice(db_session, approval=ApprovalStatus.auto_approved)
    _log(db_session, invoice, "approval", "auto_approved", hours=1)
    _log(db_session, invoice, "review", "success", hours=10)
    await db_session.commit()

    ops = await _operations(client)
    assert ops["avg_hours_to_approval"] == pytest.approx(10.0)
    assert ops["touchless_rate"] == 0


async def test_tokens_and_cost(client, db_session, monkeypatch):
    known = await _invoice(db_session)
    db_session.add_all(
        [
            AIUsage(invoice_id=known.id, input_tokens=1000, output_tokens=200),
            AIUsage(invoice_id=known.id, input_tokens=500, output_tokens=100),
        ]
    )
    partly = await _invoice(db_session)
    db_session.add_all(
        [
            AIUsage(invoice_id=partly.id, input_tokens=10, output_tokens=10),
            AIUsage(invoice_id=partly.id, input_tokens=None, output_tokens=None),
        ]
    )
    old = await _invoice(db_session)
    await db_session.commit()

    ops = await _operations(client)
    assert (ops["usage_known"], ops["usage_unknown"]) == (1, 2)
    assert ops["avg_tokens"] == 1800
    assert ops["avg_cost_usd"] is None  # no price set

    monkeypatch.setattr(settings, "ai_input_price_per_million", 2.0)
    monkeypatch.setattr(settings, "ai_output_price_per_million", 10.0)
    assert (await _operations(client))["avg_cost_usd"] == pytest.approx(0.006)

    detail = (await client.get(f"/api/v1/invoices/{known.id}")).json()
    assert detail["ai_usage"] == {
        "input_tokens": 1500,
        "output_tokens": 300,
        "estimated_cost_usd": pytest.approx(0.006),
    }
    assert (await client.get(f"/api/v1/invoices/{old.id}")).json()["ai_usage"] is None

    assert (await client.delete(f"/api/v1/invoices/{known.id}")).status_code == 200


def _reply(body: dict | str) -> httpx.Response:
    request = httpx.Request("POST", "https://model.invalid")
    if isinstance(body, str):
        return httpx.Response(
            200, text=body, headers={"content-type": "text/event-stream"}, request=request
        )
    return httpx.Response(200, json=body, request=request)


@pytest.mark.parametrize(
    "body, expected",
    [
        (
            {
                "choices": [{"message": {"content": "{}"}}],
                "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
            },
            (7, 3),
        ),
        ({"choices": [{"message": {"content": "{}"}}]}, (None, None)),
        (
            'data: {"choices":[{"delta":{"content":"{}"}}]}\n'
            'data: {"choices":[],"usage":{"prompt_tokens":4,"completion_tokens":2}}\n'
            "data: [DONE]\n",
            (4, 2),
        ),
    ],
)
def test_client_reports_tokens_from_the_reply(body, expected):
    calls: list = []
    token = usage_log.set(calls)
    try:
        with patch("app.core.llm_client.httpx.post", return_value=_reply(body)):
            llm_client.complete_json("p", system="s")
    finally:
        usage_log.reset(token)
    assert calls == [expected]


async def test_recording_marks_earlier_runs_unknown(db_session):
    old = await _invoice(db_session)
    _log(db_session, old, "extraction", "success")
    new = await _invoice(db_session)
    await db_session.commit()

    for invoice in (old, new):
        async with record_ai_usage(db_session, invoice.id):
            usage_log.get().append((5, 1))

    rows = list(await db_session.scalars(select(AIUsage)))
    assert sorted((r.input_tokens is None, r.invoice_id == old.id) for r in rows) == [
        (False, False),
        (False, True),
        (True, True),
    ]


async def test_pipeline_stores_usage_and_auto_approval_time(
    db_session, monkeypatch, sample_jpg_bytes
):
    from app.core.storage import storage
    from app.workers.invoice_worker import _process_invoice

    def fake_extract(images):
        usage_log.get().append((100, 20))
        return {
            "extracted_data": {"vendor_name": "Acme", "grand_total": 10},
            "line_items": [],
            "confidence_scores": [],
        }

    monkeypatch.setattr(settings, "approval_threshold", 1000.0)
    monkeypatch.setattr(settings, "run_pipeline_inline", True)
    invoice = await _invoice(db_session, InvoiceStatus.pending)
    invoice.file_path = storage.save("s.jpg", sample_jpg_bytes)
    invoice.file_type = "jpg"
    await db_session.commit()

    with (
        patch("app.services.preprocessor.convert_to_images", return_value=[sample_jpg_bytes]),
        patch("app.services.extractor.extract_invoice_data", fake_extract),
        patch("app.workers.invoice_worker._deliver_webhook_inline"),
    ):
        await _process_invoice(str(invoice.id), invoice, db_session)

    usage = list(await db_session.scalars(select(AIUsage)))
    assert [(u.input_tokens, u.output_tokens) for u in usage] == [(100, 20)]
    approvals = list(
        await db_session.scalars(select(ProcessingLog).where(ProcessingLog.step == "approval"))
    )
    assert [a.status for a in approvals] == ["auto_approved"]
