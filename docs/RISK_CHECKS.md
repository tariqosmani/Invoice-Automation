# Risk checks

Run after matching and before approval, and again every time a review is saved.
Code: `app/services/risk.py`.

| Flag | Raised when |
|------|-------------|
| `same_file` | Another invoice has exactly the same file |
| `same_number` | Same vendor and invoice number, ignoring case, punctuation, leading zeros and company endings (Ltd, GmbH) |
| `similar_invoice` | Same vendor, amount and currency, issue dates at most 7 days apart |
| `bank_changed` | Bank details differ from the ones recorded for the vendor |
| `unusual_amount` | Total is over 3 times the vendor's median (needs 3 finished invoices) |
| `totals` | Subtotal, tax and discount do not give the total (over 0.05), or the lines do not give the subtotal (over 1.00) |

An open flag sets `needs_review` and blocks auto-approval, approval (screen and email link) and the Xero push.
Rejecting stays possible.
An email link also cannot approve any invoice that is not `done`, flagged or not.

## Clearing

On `/review`, or `POST /api/v1/invoices/{id}/flags/{flag_id}/clear` with `cleared_by` and an optional `note`.
It is written to the processing log. Then press "Save and mark reviewed", and approve.
The name is what the person types; API keys do not identify people.

## Vendor bank details

Only `PUT /api/v1/vendors/{id}/bank-details` (or the button on the review screen) writes them.
Until they are recorded for a vendor, `bank_changed` cannot be raised for that vendor.
