# Operations dashboard

Shown on `/review` (button "Dashboard") and in `GET /api/v1/invoices/stats` under `operations`.
Code: `app/services/dashboard.py`. All numbers are over all time and all organisations.

A **finished** invoice has status `done`, `needs_review` or `failed`. Pending and processing ones are left out.
A number with nothing to measure shows as unknown (`null`), never as 0.

| Number | Formula |
|--------|---------|
| Touchless rate | Touchless invoices / finished invoices. Touchless: `done`, approved automatically, no risk flag ever, never saved on the review screen, never reprocessed |
| Exception rate | Invoices with a problem / finished invoices. Problem: `needs_review` or `failed` now, or any risk flag ever (also cleared), or saved on the review screen |
| On hold now | Finished invoices that are `needs_review` or `failed` |
| Hold reasons | For invoices on hold: each open risk flag type, processing failure, purchase order or receipt matching discrepancy, or remaining validation and confidence checks. One invoice can count under several reasons |
| Three-way matching | Finished invoices grouped by their latest receipt match result. Orders that use two-way matching are excluded |
| Receipt to approval | Average of (approval time - time received) over `done` invoices that are approved. Approval time is the `approval` entry in the processing log, or the last review save if that is later |
| AI tokens per invoice | (input + output tokens) / invoices whose tokens are all known. All runs of an invoice are added, including reprocessing, payment-term parsing and the exception agent |
| AI cost per invoice | Average of (input x input price + output x output price) / 1,000,000, over the same invoices |

The two rates do not add up to 100%: an invoice without problems that a person approves is in neither.
With `APPROVAL_THRESHOLD=0` every invoice needs a person, so the touchless rate is 0%.

## AI tokens

The counts come from the model reply and are stored in `ai_usage` (migration `005`), one row per reply.
They are **unknown**, and left out of the averages, when:

- the invoice was processed before this was recorded (also if it is reprocessed later);
- the reply did not report them;
- no model reply was received for the invoice.

A request that fails with no reply is not counted.

## Prices

`AI_INPUT_PRICE_PER_MILLION` and `AI_OUTPUT_PRICE_PER_MILLION` in `.env`, in USD. If either is unset,
the screen shows tokens and "cost unknown". There is one pair of prices: after changing the model,
older invoices are also estimated at the new prices.

## Approval times of old invoices

Approvals made by a person were already in the processing log, so old ones count.
Automatic approvals were not logged before this change, so those invoices are left out of the average.

## Names on the screen

| Screen | Number above |
|--------|--------------|
| Done without a person | Touchless rate, shown as a count and a percent |
| Had a problem | Exception rate, shown as a count and a percent |
| N invoices need your attention | On hold now |
| What needs fixing | Hold reasons |
| Time to approve | Receipt to approval |
| AI use per invoice | AI tokens per invoice |

"Where your invoices are" counts invoices by status, including waiting and processing ones.
