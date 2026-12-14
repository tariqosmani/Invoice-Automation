# Exception agent (F5a: investigate)

Explains why a held invoice is held. Code: `app/services/agent.py`.

## When it runs
Only when a person presses **Investigate** on `/review`, or calls
`POST /api/v1/invoices/{id}/investigate`. It accepts only invoices that are `needs_review`
or have an open risk flag (else 409). The pipeline never starts it.

## What it can do
Read only, through five tools that take no arguments, so they are limited to this invoice
and its vendor: `get_invoice`, `get_processing_log`, `get_vendor`, `get_purchase_orders`,
`get_vendor_invoices`.

It cannot change invoice data, send email, approve or push anywhere.
Text from documents is treated as data. The result is a suggestion for a person.

## Result
`why_held`, `evidence`, `proposed_fix` and `confidence` (0 to 1), saved in `agent_reports`.
The latest one is shown on the invoice.

At most 6 model calls. If the cap is hit or the reply is not valid, nothing is saved,
the answer is HTTP 502 and the invoice stays held.

Each tool call is written to the processing log (step `agent`), and its AI tokens are counted
on the dashboard.

## Model
Needs an OpenAI-compatible provider (`custom` or `openai`) with tool calling.
OpenRouter lists `tools` for `nvidia/nemotron-3.5-super-vl:free`; no real call has been made yet.

Vendor, order and earlier-invoice data, bank details included, is sent to the model provider.
