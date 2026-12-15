# Exception agent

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

## Apply or reject a fix

On `/review`, compare the proposed before-and-after values with the invoice, then select
**Apply proposed fix** or **Reject proposed fix**. Both actions record the reviewer's name.
The API takes `{"decision": "approve", "decided_by": "Alex"}` (or `"reject"`) at
`POST /api/v1/invoices/{id}/agent-reports/{report_id}/decision`.

The agent can propose corrections to the invoice number, issue or due date, currency, subtotal,
tax, discount or grand total. A person can decide the latest pending proposal on a held
invoice. If any proposed field has changed since investigation, run the investigation again.
Reports containing advice alone remain available to read.

Applying a fix saves the corrections, runs extraction validation and risk checks, and logs
the report ID, reviewer, and before-and-after values under `agent_fix`. Rejection logs the
decision and leaves invoice data intact. Finish the normal review after applying a fix,
including explicit clearance of any open flags. Proposal approval keeps the invoice on hold.

## Supplier email drafts

If a held invoice needs supplier contact, **Investigate** can save a draft subject and
message with the report. Review and edit them on `/review`, then select **Open in email app**.
Add the supplier’s verified address and send from your email app. The review screen keeps
edits until you leave or reload the invoice. Opening a draft leaves the hold and risk flags in place.

## Model
Needs an OpenAI-compatible provider (`custom` or `openai`) with tool calling.
Verified with OpenRouter's `nvidia/nemotron-3.5-super-vl:free` on a synthetic duplicate invoice.
The model used all five tools, identified the duplicate flag and returned a report. The invoice
stayed held with approval pending.

Vendor, order and earlier-invoice data, bank details included, is sent to the model provider.
