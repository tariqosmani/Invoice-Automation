# Database Schema

13 SQLAlchemy models in `app/models/`, all with UUID primary keys.

| Model | Table | Main fields |
|-------|-------|-------------|
| `Organization` | organizations | name, email_config, webhook_url, settings |
| `Invoice` | invoices | status, source, file_path, confidence_score, needs_review, approval_status, po_match_status, payment_status, due_date, vendor_id, matched_po_id, xero_invoice_id |
| `ExtractedData` | extracted_data | invoice and vendor details, customer, subtotal, tax_total, grand_total, currency, raw_extraction |
| `LineItem` | line_items | line_number, description, quantity, unit_price, tax_amount, net_amount |
| `ExtractionConfidence` | extraction_confidence | field_name, confidence, reviewed, corrected_value |
| `ProcessingLog` | processing_logs | step, status, message, duration_ms |
| `ApiKey` | api_keys | key_hash, client_name, rate_limit_per_minute, is_active |
| `ApprovalToken` | approval_tokens | token, approver_email, expires_at, used_at, action |
| `PurchaseOrder` | purchase_orders | po_number, vendor_name, line_items (JSON text), status |
| `POMatch` | po_matches | invoice_id, po_id, match_confidence, discrepancies |
| `Vendor` | vendors | canonical_name, aliases (JSON text), tax_id, is_approved |
| `WebhookDelivery` | webhook_deliveries | webhook_url, attempt_number, status, response_code |
| `XeroCredential` | xero_credentials | organization_id (unique), access_token, refresh_token, tenant_id, tenant_name |

## Relationships

```
Organization 1 → N Invoice
Organization 1 → 1 XeroCredential
Invoice      1 → 1 ExtractedData
Invoice      1 → N LineItem, ExtractionConfidence, ProcessingLog, ApprovalToken, POMatch, WebhookDelivery
Vendor       1 → N Invoice
PurchaseOrder 1 → N POMatch
```

## Migrations

`alembic upgrade head` runs `001` (API keys) → `002` (core tables) → `003` (Xero). `init_db()` also creates missing tables at API start, for development.
