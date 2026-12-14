"""Webhook configuration API routes."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import get_api_key
from app.database import get_session
from app.models.organization import DEFAULT_ORGANIZATION_ID, Organization
from app.models.webhook_delivery import WebhookDelivery
from app.schemas import OrganizationID, WebhookConfigRequest, WebhookDeliveryResponse
from app.services.ingestion import ensure_default_organization

router = APIRouter(
    prefix="/api/v1/settings",
    tags=["Settings"],
    dependencies=[Depends(get_api_key)],
)


@router.post("/webhook")
async def configure_webhook(
    config: WebhookConfigRequest,
    organization_id: OrganizationID = DEFAULT_ORGANIZATION_ID,
    db: AsyncSession = Depends(get_session),
) -> dict:
    """Configure webhook URL for invoice events."""
    org = await db.get(Organization, organization_id)
    if org is None and organization_id == DEFAULT_ORGANIZATION_ID:
        org = await ensure_default_organization(db)
    elif org is None:
        org = Organization(id=organization_id, name="Default Organization")
        db.add(org)

    org.webhook_url = config.url
    webhook_settings = {**(org.settings or {}), "webhook_events": config.events}
    if "secret" in config.model_fields_set:
        webhook_settings["webhook_secret"] = config.secret
    org.settings = webhook_settings

    return {
        "message": "Webhook configured",
        "url": config.url,
        "events": config.events,
    }


@router.get("/webhook")
async def get_webhook_config(
    organization_id: OrganizationID = DEFAULT_ORGANIZATION_ID,
    db: AsyncSession = Depends(get_session),
) -> dict:
    """Get current webhook configuration."""
    org = await db.get(Organization, organization_id)

    if not org or not org.webhook_url:
        return {"configured": False, "url": None, "events": []}

    events = []
    if org.settings and "webhook_events" in org.settings:
        events = org.settings["webhook_events"]

    return {
        "configured": True,
        "url": org.webhook_url,
        "events": events,
    }


@router.get("/webhook/deliveries", response_model=list[WebhookDeliveryResponse])
async def get_webhook_deliveries(
    invoice_id: uuid.UUID | None = Query(None),
    status: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_session),
) -> list[WebhookDeliveryResponse]:
    """Get webhook delivery history with optional filtering."""
    query = select(WebhookDelivery).order_by(WebhookDelivery.created_at.desc())

    if invoice_id:
        query = query.where(WebhookDelivery.invoice_id == invoice_id)
    if status:
        query = query.where(WebhookDelivery.status == status)

    query = query.offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(query)
    deliveries = result.scalars().all()

    return [WebhookDeliveryResponse.model_validate(d) for d in deliveries]
