import hashlib
import hmac
from io import BytesIO
from unittest.mock import Mock

from httpx import AsyncClient, Response
from PIL import Image

from app.config import settings
from app.core import redis
from app.core.auth import get_api_key
from app.core.llm_client import llm_client
from app.main import app
from app.models.api_key import ApiKey
from app.workers import invoice_worker


async def test_upload_batch_and_reprocess_run_with_no_redis(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "run_pipeline_inline", True)
    monkeypatch.setattr(settings, "approval_threshold", 1000)
    key = "test-inline-key"
    monkeypatch.delitem(app.dependency_overrides, get_api_key)
    redis_lookup = Mock(side_effect=AssertionError("Inline mode reached Redis"))
    monkeypatch.setattr(redis, "get_redis", redis_lookup)
    for task in (invoice_worker.process_invoice_task, invoice_worker.deliver_webhook_task):
        monkeypatch.setattr(
            task, "delay", Mock(side_effect=AssertionError("Inline mode queued work"))
        )
    monkeypatch.setattr(
        llm_client,
        "extract",
        Mock(
            side_effect=[
                {
                    "invoice_number": f"INL-{number}",
                    "vendor_name": "Supplier",
                    "grand_total": 10,
                    "line_items": [],
                }
                # Three uploads, then a reprocess of the first.
                for number in (1, 2, 3, 1)
            ]
        ),
    )
    db_session.add(
        ApiKey(key_hash=hashlib.sha256(key.encode()).hexdigest(), client_name="Inline fixture")
    )
    await db_session.commit()

    deliveries = []
    original_post = AsyncClient.post

    async def fake_post(self, url, *args, **kwargs):
        if url == "https://hooks.invalid/test":
            body = kwargs["content"]
            signed = hmac.digest(b"test-hook", body, "sha256").hex()
            assert kwargs["headers"]["X-Webhook-Signature"] == f"sha256={signed}"
            deliveries.append(body)
            status = 503 if len(deliveries) == 1 else 200
            return Response(status, request=self.build_request("POST", url))
        return await original_post(self, url, *args, **kwargs)

    monkeypatch.setattr(AsyncClient, "post", fake_post)
    client.headers["X-API-Key"] = key
    configured = await client.post(
        "/api/v1/settings/webhook",
        json={"url": "https://hooks.invalid/test", "secret": "test-hook"},
    )
    assert configured.status_code == 200
    assert "secret" not in configured.json()
    await db_session.commit()
    uploads = []
    for colour in ("black", "white", "red"):
        image = BytesIO()
        Image.new("RGB", (16, 16), colour).save(image, format="PNG")
        uploads.append(("inline.png", image.getvalue(), "image/png"))
    upload = uploads[0]

    single = await client.post("/api/v1/invoices/upload", files={"file": upload})
    assert single.status_code == 201
    invoice = single.json()
    assert invoice["status"] == "done"
    batch = await client.post(
        "/api/v1/invoices/upload/batch", files=[("files", other) for other in uploads[1:]]
    )
    assert batch.status_code == 201
    assert [item["status"] for item in batch.json()] == ["done", "done"]
    repeat = await client.post(f"/api/v1/invoices/{invoice['id']}/reprocess")
    assert repeat.json()["status"] == "done"
    delivery_log = await client.get("/api/v1/settings/webhook/deliveries")
    statuses = [row["status"] for row in delivery_log.json()]
    assert statuses.count("delivered") == 4
    assert statuses.count("failed") == 1
    assert len(deliveries) == 5
    redis_lookup.assert_not_called()


def test_beat_defaults_to_worker_queue():
    celery = invoice_worker.celery_app
    for schedule in celery.conf.beat_schedule.values():
        queue = schedule.get("options", {}).get("queue", celery.conf.task_default_queue)
        assert queue == celery.conf.task_default_queue
