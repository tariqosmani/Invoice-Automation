"""Pydantic schemas for API request/response validation."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, Optional

from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    StringConstraints,
    ValidationInfo,
    field_validator,
)
from sqlalchemy import Numeric, String

from app.models.extracted_data import ExtractedData
from app.models.organization import DEFAULT_ORGANIZATION_ID

OrganizationID = Annotated[
    uuid.UUID,
    BeforeValidator(lambda value: DEFAULT_ORGANIZATION_ID if value == "default" else value),
]

# ─── Line Items ───────────────────────────────────────────────────


class AccountSuggestion(BaseModel):
    account_code: str
    confidence: float
    matching_lines: int


class LineAccountRequest(BaseModel):
    account_code: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)
    ]


class LineItemResponse(BaseModel):
    id: uuid.UUID
    line_number: int
    description: Optional[str] = None
    quantity: Optional[Decimal] = None
    unit: Optional[str] = None
    unit_price: Optional[Decimal] = None
    tax_rate: Optional[Decimal] = None
    tax_amount: Optional[Decimal] = None
    discount_amount: Optional[Decimal] = None
    net_amount: Optional[Decimal] = None
    gross_amount: Optional[Decimal] = None
    item_code: Optional[str] = None
    account_code: str | None = None
    account_suggestion: AccountSuggestion | None = None

    model_config = {"from_attributes": True}


# ─── Extracted Data ───────────────────────────────────────────────


class ExtractedDataResponse(BaseModel):
    id: uuid.UUID
    invoice_id: uuid.UUID
    invoice_number: Optional[str] = None
    invoice_type: Optional[str] = None
    issue_date: Optional[date] = None
    due_date: Optional[date] = None
    period_start: Optional[date] = None
    period_end: Optional[date] = None
    currency: Optional[str] = None
    language: Optional[str] = None
    payment_terms: Optional[str] = None
    po_number: Optional[str] = None
    notes: Optional[str] = None

    vendor_name: Optional[str] = None
    vendor_address: Optional[str] = None
    vendor_tax_id: Optional[str] = None
    vendor_email: Optional[str] = None
    vendor_phone: Optional[str] = None
    vendor_bank_name: Optional[str] = None
    vendor_bank_account: Optional[str] = None
    vendor_bank_iban: Optional[str] = None
    vendor_bank_swift: Optional[str] = None

    customer_name: Optional[str] = None
    customer_address: Optional[str] = None
    customer_tax_id: Optional[str] = None

    subtotal: Optional[Decimal] = None
    tax_total: Optional[Decimal] = None
    discount_total: Optional[Decimal] = None
    grand_total: Optional[Decimal] = None
    amount_due: Optional[Decimal] = None
    amount_paid: Optional[Decimal] = None

    model_config = {"from_attributes": True}


# ─── Risk ─────────────────────────────────────────────────────────


PersonName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class RiskFlagResponse(BaseModel):
    id: uuid.UUID
    code: str
    reason: str
    created_at: datetime
    cleared_at: Optional[datetime] = None
    cleared_by: Optional[str] = None
    note: Optional[str] = None

    model_config = {"from_attributes": True}


class ClearFlagRequest(BaseModel):
    cleared_by: PersonName
    note: Optional[str] = Field(None, max_length=1000)


class BankDetails(BaseModel):
    iban: Optional[str] = Field(None, max_length=50)
    account: Optional[str] = Field(None, max_length=100)
    swift: Optional[str] = Field(None, max_length=20)

    model_config = {"from_attributes": True}


class BankDetailsRequest(BankDetails):
    changed_by: PersonName


# ─── Invoice ──────────────────────────────────────────────────────


class AIUsageTotals(BaseModel):
    input_tokens: int
    output_tokens: int
    estimated_cost_usd: Optional[float]


class AgentFieldChange(BaseModel):
    field_name: str
    previous_value: str | None
    corrected_value: str


class AgentFixDecision(BaseModel):
    decision: Literal["approve", "reject"]
    decided_by: PersonName

    model_config = {"extra": "forbid"}


class SupplierEmailDraft(BaseModel):
    subject: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]
    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=3000)]

    model_config = {"extra": "forbid"}

    @field_validator("subject", mode="before")
    @classmethod
    def single_line_subject(cls, value):
        if isinstance(value, str) and any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("The email subject must be a single line")
        return value


class AgentReportResponse(BaseModel):
    id: uuid.UUID
    why_held: str
    evidence: list[str]
    proposed_fix: str
    confidence: float
    created_at: datetime
    changes: list[AgentFieldChange] | None
    decision: Literal["approve", "reject"] | None
    supplier_email_draft: SupplierEmailDraft | None

    model_config = {"from_attributes": True}


class ReceiptMatchIssue(BaseModel):
    code: str
    reason: str


class ReceiptMatchLine(BaseModel):
    po_line_number: int
    description: str
    ordered_quantity: Decimal | None
    received_quantity: Decimal
    previously_billed: Decimal
    invoice_quantity: Decimal


class ReceiptMatchResponse(BaseModel):
    po_number: str
    status: Literal["matched", "awaiting_receipt", "mismatch"]
    receipts: list[str]
    lines: list[ReceiptMatchLine]
    issues: list[ReceiptMatchIssue]


class InvoiceResponse(BaseModel):
    id: uuid.UUID
    organization_id: Optional[uuid.UUID] = None
    status: str
    source: str
    original_filename: str
    file_type: str
    file_size: int
    confidence_score: Optional[float] = None
    needs_review: bool
    is_duplicate: bool
    error_message: Optional[str] = None
    processed_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime

    approval_status: str
    confidence: dict[str, float] = {}
    risk_flags: list[RiskFlagResponse] = []
    vendor_id: Optional[uuid.UUID] = None
    vendor_record_bank: Optional[BankDetails] = None
    ai_usage: Optional[AIUsageTotals] = None  # None: unknown
    agent_report: Optional[AgentReportResponse] = None  # the latest one
    receipt_match: ReceiptMatchResponse | None = None

    extracted_data: Optional[ExtractedDataResponse] = None
    line_items: list[LineItemResponse] = []

    model_config = {"from_attributes": True}


class InvoiceListResponse(BaseModel):
    id: uuid.UUID
    status: str
    source: str
    original_filename: str
    file_type: str
    confidence_score: Optional[float] = None
    needs_review: bool
    is_duplicate: bool
    vendor_name: Optional[str] = None
    invoice_number: Optional[str] = None
    grand_total: Optional[Decimal] = None
    currency: Optional[str] = None
    created_at: datetime

    model_config = {"from_attributes": True}


class PaginatedResponse(BaseModel):
    items: list[Any]
    total: int
    page: int
    page_size: int
    total_pages: int


# ─── Upload ───────────────────────────────────────────────────────


class UploadResponse(BaseModel):
    id: uuid.UUID
    filename: str
    status: str
    message: str = "Invoice uploaded and queued for processing."


# ─── Review ───────────────────────────────────────────────────────


class FieldCorrection(BaseModel):
    field_name: str = Field(..., description="Name of the field being corrected")
    corrected_value: str | date | Decimal | None = Field(
        None, description="Human-provided correct value"
    )
    reviewer_notes: Optional[str] = None

    @field_validator("field_name")
    @classmethod
    def allow_extracted_fields(cls, value: str) -> str:
        if value not in ExtractedDataResponse.model_fields or value in {"id", "invoice_id"}:
            raise ValueError("Field is not an editable invoice field")
        return value

    @field_validator("corrected_value", mode="before")
    @classmethod
    def convert_value(cls, value, info: ValidationInfo):
        if value is None or "field_name" not in info.data:
            return value
        column_type = ExtractedData.__table__.c[info.data["field_name"]].type
        if column_type.python_type is date:
            if not isinstance(value, str):
                raise ValueError("Expected an ISO date in YYYY-MM-DD format")
            return date.fromisoformat(value)
        if isinstance(column_type, Numeric):
            from pydantic import TypeAdapter

            return TypeAdapter(
                Annotated[
                    Decimal,
                    Field(max_digits=column_type.precision, decimal_places=column_type.scale),
                ]
            ).validate_python(value)
        if not isinstance(value, str):
            raise ValueError("Expected text")
        if (
            isinstance(column_type, String)
            and column_type.length
            and len(value) > column_type.length
        ):
            raise ValueError(f"Text must be at most {column_type.length} characters")
        return value


class ReviewRequest(BaseModel):
    corrections: list[FieldCorrection]


class AgentCorrection(FieldCorrection):
    field_name: Literal[
        "invoice_number",
        "issue_date",
        "due_date",
        "currency",
        "subtotal",
        "tax_total",
        "discount_total",
        "grand_total",
    ]
    corrected_value: str | date | Decimal

    @field_validator("corrected_value")
    @classmethod
    def require_value(cls, value: str | date | Decimal) -> str | date | Decimal:
        if isinstance(value, str) and not value.strip():
            raise ValueError("A correction needs a value")
        return value


class ReviewResponse(BaseModel):
    invoice_id: uuid.UUID
    status: str
    corrections_applied: int


# ─── Stats ────────────────────────────────────────────────────────


class MonthlySpend(BaseModel):
    month: str  # "2025-01"
    total: float
    count: int


class TopVendor(BaseModel):
    name: str
    total: float
    count: int


class HoldReason(BaseModel):
    reason: str
    count: int


class Operations(BaseModel):
    """None means unknown or nothing to measure, never zero."""

    finished: int
    touchless_rate: Optional[float]
    exception_rate: Optional[float]
    held: int
    hold_reasons: list[HoldReason]
    receipt_match_counts: dict[str, int]
    avg_hours_to_approval: Optional[float]
    approval_count: int
    usage_known: int
    usage_unknown: int
    avg_tokens: Optional[float]
    avg_cost_usd: Optional[float]


class DashboardStats(BaseModel):
    total_invoices: int
    processed_today: int
    needs_review: int
    failed: int
    average_confidence: float
    total_amount_processed: Decimal
    invoices_by_status: dict[str, int]
    invoices_by_vendor: list[dict[str, Any]]
    # Enhanced analytics
    total_amount_by_currency: dict[str, float] = {}
    avg_processing_time_seconds: float = 0.0
    top_vendors: list[TopVendor] = []
    monthly_spend: list[MonthlySpend] = []
    anomaly_rate: Optional[float] = None
    operations: Operations


# ─── Webhook Delivery ─────────────────────────────────────────────


class WebhookDeliveryResponse(BaseModel):
    id: uuid.UUID
    organization_id: Optional[uuid.UUID] = None
    invoice_id: uuid.UUID
    webhook_url: str
    event_type: str
    attempt_number: int
    status: str
    response_code: Optional[int] = None
    response_body: Optional[str] = None
    error_message: Optional[str] = None
    attempted_at: Optional[datetime] = None
    delivered_at: Optional[datetime] = None
    created_at: datetime

    model_config = {"from_attributes": True}


# ─── Export ───────────────────────────────────────────────────────


class ExportRequest(BaseModel):
    invoice_ids: Optional[list[uuid.UUID]] = None
    date_from: Optional[date] = None
    date_to: Optional[date] = None
    format: str = "csv"  # csv or json


# ─── Email Config ─────────────────────────────────────────────────


class EmailConfigRequest(BaseModel):
    host: str
    port: int = 993
    username: str
    password: str
    check_interval: int = 300
    ssl: bool = True


class EmailConfigResponse(BaseModel):
    host: str
    port: int
    username: str
    check_interval: int
    ssl: bool
    is_configured: bool


# ─── Webhook ──────────────────────────────────────────────────────


class WebhookConfigRequest(BaseModel):
    url: str
    events: list[str] = ["invoice.processed", "invoice.failed"]
    secret: Optional[str] = None


# ─── Processing Log ───────────────────────────────────────────────


class ProcessingLogResponse(BaseModel):
    id: uuid.UUID
    invoice_id: uuid.UUID
    step: str
    status: str
    message: Optional[str] = None
    duration_ms: Optional[int] = None
    created_at: datetime

    model_config = {"from_attributes": True}
