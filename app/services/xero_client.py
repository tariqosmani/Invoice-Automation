"""Xero SDK integration — wraps ``xero-python`` with async DB-backed token management.

Provides ``XeroClient`` which manages the SDK ``ApiClient`` lifecycle,
handles token refresh, and exposes convenience methods for pushing
invoices via the Xero Accounting API.
"""

from __future__ import annotations

import logging
from datetime import timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from xero_python.accounting import (
    AccountingApi,
    Contact,
    CurrencyCode,
    Invoices,
    LineAmountTypes,
    LineItem,
)
from xero_python.accounting import (
    Invoice as SdkInvoice,
)
from xero_python.api_client import ApiClient
from xero_python.api_client.configuration import Configuration
from xero_python.api_client.oauth2 import OAuth2Token
from xero_python.exceptions import ApiException
from xero_python.identity import IdentityApi

from app.config import settings
from app.models.invoice import Invoice, InvoiceStatus
from app.models.xero_credential import XeroCredential

logger = logging.getLogger(__name__)

# ─── Token Management (async, DB-backed) ──────────────────────────────


async def get_valid_credential(
    db: AsyncSession,
    org_id: UUID,
) -> Optional[XeroCredential]:
    """Fetch a Xero credential for an organization.

    Returns ``None`` if no credential exists.
    """
    result = await db.execute(
        select(XeroCredential).where(XeroCredential.organization_id == org_id)
    )
    return result.scalar_one_or_none()


async def refresh_access_token(
    db: AsyncSession,
    credential: XeroCredential,
) -> str:
    """Refresh the Xero access token if expired or about to expire.

    Uses the standard Authorization Code flow with ``client_secret``
    (or PKCE if no secret is configured).  Mutates ``credential`` in
    place and flushes to DB.

    Returns the (possibly refreshed) access token.
    """
    from datetime import datetime, timedelta, timezone

    import httpx

    now = datetime.now(timezone.utc)
    # Refresh if expires within 5 minutes
    expires_at = credential.token_expires_at
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at is not None and expires_at > now + timedelta(minutes=5):
        return credential.access_token  # Still valid

    logger.info("Refreshing Xero token for org %s", credential.organization_id)

    data: dict[str, Any] = {
        "grant_type": "refresh_token",
        "refresh_token": credential.refresh_token,
        "client_id": settings.xero_client_id,
    }
    # Include secret for Web app flow; omit for Desktop PKCE
    if settings.xero_client_secret:
        data["client_secret"] = settings.xero_client_secret

    async with httpx.AsyncClient() as client:
        resp = await client.post(
            "https://identity.xero.com/connect/token",
            data=data,
            timeout=15.0,
        )
        resp.raise_for_status()
        token_data = resp.json()

    new_access = token_data["access_token"]
    new_refresh = token_data.get("refresh_token", credential.refresh_token)
    expires_in = token_data.get("expires_in", 1800)

    credential.access_token = new_access
    credential.refresh_token = new_refresh
    credential.token_expires_at = now + timedelta(seconds=expires_in)

    await db.flush()
    return new_access


# ─── Data Mapping ─────────────────────────────────────────────────────


def build_invoice_model(
    invoice: Invoice,
    bill_account_code: str | None = None,
) -> SdkInvoice:
    """Map our DB ``Invoice`` + extracted data to an SDK ``Invoice`` model.

    This is a **pure function** (no I/O) — usable from tests and sync code
    without an ``XeroClient`` instance.

    Raises ``ValueError`` if the invoice has no extracted data.
    """
    ed = invoice.extracted_data
    if not ed:
        raise ValueError(f"Invoice {invoice.id} has no extracted data")
    account_code = (bill_account_code or settings.xero_bill_account_code).strip()
    if not account_code:
        raise ValueError("XERO_BILL_ACCOUNT_CODE is empty")

    sdk_line_items, subtotal, tax_total = _reconcile_bill(invoice, account_code)

    due_date = invoice.due_date or ed.due_date
    if due_date is None and ed.issue_date is not None:
        due_date = ed.issue_date + timedelta(days=30)
    sdk_invoice = SdkInvoice(
        type="ACCPAY",
        contact=Contact(name=ed.vendor_name or "Unknown Vendor"),
        date=ed.issue_date if ed.issue_date else None,
        due_date=due_date,
        line_amount_types=LineAmountTypes.EXCLUSIVE,
        line_items=sdk_line_items,
        invoice_number=ed.invoice_number,
        currency_code=CurrencyCode(ed.currency) if ed.currency else None,
        status="AUTHORISED",
        sub_total=float(subtotal),
        total_tax=float(tax_total),
        total=float(subtotal + tax_total),
    )

    return sdk_invoice


class BillReconciliationError(ValueError):
    """The source amounts cannot safely be represented as a Xero bill."""


def _money(amount: Decimal) -> Decimal:
    return Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _bill_line(description, amount, tax, quantity, account_code):
    unit = (amount / quantity).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    if _money(unit * quantity) != amount:
        # Preserve the extended amount when four unit-price decimals cannot express it.
        quantity, unit = Decimal(1), amount
    return LineItem(
        description=description,
        quantity=float(quantity),
        unit_amount=float(unit),
        tax_amount=float(tax),
        tax_type="NONE" if not tax else None,
        account_code=account_code,
    )


def _reconcile_bill(invoice: Invoice, account_code: str):
    ed = invoice.extracted_data
    if ed.grand_total is None:
        raise BillReconciliationError("Invoice has no grand total to verify")
    total = _money(ed.grand_total)
    items = invoice.line_items or []
    tax_total = _money(ed.tax_total) if ed.tax_total is not None else None
    if not items:
        tax = tax_total or Decimal(0)
        amount = _money(ed.subtotal) if ed.subtotal is not None else total - tax
        discount = _money(ed.discount_total or 0)
        if amount + tax - discount == total:
            amount -= discount
        if amount + tax != total:
            raise BillReconciliationError(
                f"Bill subtotal plus tax does not match grand total {total}"
            )
        return [_bill_line("Services", amount, tax, Decimal(1), account_code)], amount, tax

    taxes = []
    for item in items:
        tax = item.tax_amount
        if tax is None and item.net_amount is not None and item.gross_amount is not None:
            tax = _money(item.gross_amount) - _money(item.net_amount)
        if tax is None and item.net_amount is not None and item.tax_rate is not None:
            tax = Decimal(str(item.net_amount)) * Decimal(str(item.tax_rate)) / 100
        if tax is None and item.tax_rate == 0:
            tax = Decimal(0)
        taxes.append(_money(tax) if tax is not None else None)
    known_tax = sum(tax or Decimal(0) for tax in taxes)
    if tax_total is not None and known_tax != tax_total:
        if taxes.count(None) != 1:
            raise BillReconciliationError(
                f"Cannot reconcile line tax {known_tax} with invoice tax {tax_total} "
                f"for total {total}"
            )
        taxes[taxes.index(None)] = tax_total - known_tax

    if any(tax is None and item.tax_rate for item, tax in zip(items, taxes, strict=True)):
        raise BillReconciliationError(f"Cannot determine line tax amounts for grand total {total}")

    tax_total = sum(tax or Decimal(0) for tax in taxes)
    remaining_discount = _money(ed.discount_total or 0) - sum(
        _money(item.discount_amount or 0) for item in items
    )
    subtotals = []
    for prices_include_tax in (False, True):
        lines = []
        subtotal = Decimal(0)
        for item, tax in zip(items, taxes, strict=True):
            tax = tax or Decimal(0)
            quantity = Decimal(str(item.quantity if item.quantity is not None else 1))
            if not quantity or item.unit_price is None:
                quantity = Decimal(1)
            if item.net_amount is not None:
                amount = _money(item.net_amount)
            elif item.gross_amount is not None:
                amount = _money(item.gross_amount) - tax
            elif item.unit_price is not None:
                original_quantity = Decimal(str(item.quantity if item.quantity is not None else 1))
                amount = _money(Decimal(str(item.unit_price)) * original_quantity)
                amount -= _money(item.discount_amount or 0)
                if prices_include_tax:
                    amount -= tax
            else:
                raise BillReconciliationError(
                    f"Line has no amount to reconcile with grand total {total}"
                )
            subtotal += amount
            lines.append(
                _bill_line(
                    item.description or "", amount, tax, quantity, item.account_code or account_code
                )
            )

        subtotals.append(subtotal)
        if subtotal + tax_total == total:
            return lines, subtotal, tax_total
        if remaining_discount > 0 and subtotal + tax_total - remaining_discount == total:
            lines.append(
                _bill_line(
                    "Invoice discount", -remaining_discount, Decimal(0), Decimal(1), account_code
                )
            )
            return lines, subtotal - remaining_discount, tax_total

    raise BillReconciliationError(
        f"Bill line totals {subtotals[0]} / {subtotals[1]} plus tax {tax_total} "
        f"cannot match invoice grand total {total}"
    )


# ─── Synchronous SDK Wrapper ──────────────────────────────────────────


class XeroClient:
    """Synchronous wrapper around the xero-python SDK.

    Used to push invoices to Xero.  Callers are responsible for ensuring
    the credential has a valid (non-expired) access token before creating
    this instance — use :func:`get_valid_credential` + :func:`refresh_access_token`
    on the async side first.

    Intended for use from Celery workers (or from async code via ``asyncio.to_thread``).
    """

    def __init__(self, credential: XeroCredential):
        if not credential.access_token:
            raise ValueError("Xero credential has no access_token")

        self.credential = credential

        config = Configuration(
            debug=settings.debug,
            oauth2_token=OAuth2Token(
                client_id=settings.xero_client_id or "",
                client_secret=settings.xero_client_secret or "",
            ),
        )
        self._api_client = ApiClient(config)

        # Register a token getter — required by the SDK before any API
        # call.  Returns the current token data dict (including ``scope``
        # which the SDK expects).
        @self._api_client.oauth2_token_getter
        def _get_token():  # noqa: ANN202
            return {
                "access_token": self.credential.access_token,
                "refresh_token": self.credential.refresh_token,
                "expires_at": (self._expires_at.timestamp() if self._expires_at else None),
                "expires_in": 1800,
                "token_type": "Bearer",
                "scope": "offline_access accounting.invoices accounting.contacts",
            }

        # Register a no-op token saver — the SDK requires one before
        # ``set_oauth2_token``.  We manage token persistence ourselves
        # via the async DB layer.
        @self._api_client.oauth2_token_saver
        def _save_token(token):  # noqa: ANN202
            pass

        self._set_token()

    @property
    def _expires_at(self):
        """Token expiry as UTC. SQLite returns it without a timezone."""
        value = self.credential.token_expires_at
        if value is not None and value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value

    # ── Token helpers ──────────────────────────────────────────────

    def _set_token(self) -> None:
        """Copy the credential's token data onto the SDK ApiClient."""
        expires_at = self._expires_at.timestamp() if self._expires_at else None
        self._api_client.set_oauth2_token(
            {
                "access_token": self.credential.access_token,
                "refresh_token": self.credential.refresh_token,
                "expires_at": expires_at,
                "expires_in": 1800,
                "token_type": "Bearer",
                "scope": "offline_access accounting.invoices accounting.contacts",
            }
        )

    # ── API accessors ──────────────────────────────────────────────

    @property
    def _accounting(self) -> AccountingApi:
        return AccountingApi(self._api_client)

    @property
    def _identity(self) -> IdentityApi:
        return IdentityApi(self._api_client)

    @property
    def tenant_id(self) -> Optional[str]:
        return self.credential.tenant_id

    # ── Public API ─────────────────────────────────────────────────

    def get_connections(self) -> list[dict[str, Any]]:
        """List Xero tenant connections for the current credential.

        Equivalent to ``GET https://api.xero.com/connections``.
        """
        return self._identity.get_connections()

    def push_invoice(self, invoice: Invoice) -> Optional[str]:
        """Push an invoice to Xero via the Accounting API.

        Returns the Xero ``InvoiceID`` as a string on success, or ``None``
        on failure (already logged).
        """
        if not self.tenant_id:
            logger.error(
                "No Xero tenant configured for org %s",
                self.credential.organization_id,
            )
            return None

        # Build SDK invoice model
        try:
            sdk_invoice = build_invoice_model(invoice)
        except BillReconciliationError as exc:
            invoice.status = InvoiceStatus.needs_review
            invoice.needs_review = True
            invoice.error_message = str(exc)
            logger.warning("Xero bill %s held for review: %s", invoice.id, exc)
            return None
        except ValueError as exc:
            logger.error("Cannot push to Xero: %s", exc)
            return None

        # Push via SDK
        try:
            created: Invoices = self._accounting.create_invoices(
                xero_tenant_id=self.tenant_id,
                invoices=Invoices(invoices=[sdk_invoice]),
                idempotency_key=str(invoice.id),
                unitdp=4,
            )
        except ApiException as exc:
            logger.error(
                "Xero API error for invoice %s: %s — %s",
                invoice.id,
                exc.reason,
                getattr(exc, "body", None),
            )
            return None
        except Exception as exc:
            logger.error("Xero SDK error for invoice %s: %s", invoice.id, exc)
            return None

        # Extract created invoice ID
        if created and created.invoices:
            xero_id = created.invoices[0].invoice_id
            logger.info(
                "Pushed invoice %s to Xero, got InvoiceID=%s",
                invoice.id,
                xero_id,
            )
            return str(xero_id) if xero_id else None

        logger.warning(
            "Xero create_invoices response had no invoices: %s",
            created,
        )
        return None
