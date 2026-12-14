"""Send JSON webhook events and sign the exact request body when configured."""

import hmac
import json

import httpx


async def send_webhook(url: str, payload: dict, secret: str | None = None) -> httpx.Response:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if secret:
        digest = hmac.digest(secret.encode("utf-8"), body, "sha256").hex()
        headers["X-Webhook-Signature"] = f"sha256={digest}"
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.post(url, content=body, headers=headers)
        response.raise_for_status()
    return response
