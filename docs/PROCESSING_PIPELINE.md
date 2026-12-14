# Processing Pipeline

Lives in `app/workers/invoice_worker.py` (`_run_pipeline`). This describes the intended flow; several steps are currently broken, see Known bugs in [CLAUDE.md](../CLAUDE.md).

Ingestion happens first, in `services/ingestion.py`: check type and size, store the file, create the invoice with status `pending`.

| Step | What it does | On failure |
|------|--------------|------------|
| 1. Mark processing | status `processing` | fatal |
| 2. Preprocessing | PDF or TIFF to images | fatal |
| 3. Extraction | AI vision model reads the images | fatal |
| 4. Validation | totals check, confidence score | fatal |
| 5. Save | extracted data, line items, confidence scores | fatal |
| 6. Vendor matching | fuzzy match, 80% or more | logged |
| 7. PO matching | match purchase order, flag differences | logged |
| 8. Payment terms | due date from "Net 30" and similar | logged |
| 9. Approval | token and email with approve/reject links | logged |
| 10. Webhook | separate Celery task, retries 5 times | logged |
| 11. Airtable | invoice and line items | logged |
| 12. n8n | if `N8N_ENABLED` | logged |
| 13. Xero | only when status is `done` | logged |

Fatal steps set status `failed`. Otherwise the result is `done`, or `needs_review` when confidence is below `CONFIDENCE_THRESHOLD` (0.85) or PO matching finds differences.

`scripts/run_email_processor.py` has its own shorter copy of the pipeline (steps 1 to 5, then Airtable) and needs no Celery or Redis.

## Celery tasks

| Task | When |
|------|------|
| `process_invoice` | on upload or reprocess |
| `deliver_webhook` | after processing |
| `check_email` | every 5 minutes |
| `cleanup_temp` | every hour |
| `check_payment_due_dates` | every 24 hours |
