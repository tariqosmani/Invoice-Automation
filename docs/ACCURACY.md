# Extraction accuracy

Measured 2026-12-14 with `nvidia/nemotron-3.5-super-vl:free` on 22 of 22 synthetic invoices (English, German, French, Spanish; PDF, PNG and simulated scans).
Synthetic invoices are cleaner than real ones, so expect lower numbers in real use.

- **Precision:** of the values the model returned, how many are correct.
- **Recall:** of the values on the invoice, how many the model returned correctly.
- Invoices with no usable answer count against recall.

**Overall:** precision 99.3%, recall 64.8%.
**Invoices with no usable answer:** 2.
**Average time:** 23.8 s per invoice.
**Average tokens:** 8473 per invoice.

| Field | Correct | Precision | Recall |
|-------|---------|-----------|--------|
| invoice_number | 20 of 22 | 100.0% | 90.9% |
| invoice_type | 20 of 22 | 100.0% | 90.9% |
| issue_date | 20 of 22 | 100.0% | 90.9% |
| due_date | 20 of 22 | 100.0% | 90.9% |
| currency | 20 of 22 | 100.0% | 90.9% |
| po_number | 13 of 15 | 100.0% | 86.7% |
| vendor_name | 20 of 22 | 100.0% | 90.9% |
| vendor_tax_id | 20 of 22 | 100.0% | 90.9% |
| vendor_bank_iban | 9 of 11 | 90.0% | 81.8% |
| customer_name | 20 of 22 | 100.0% | 90.9% |
| subtotal | 20 of 22 | 100.0% | 90.9% |
| tax_total | 20 of 22 | 100.0% | 90.9% |
| grand_total | 20 of 22 | 100.0% | 90.9% |
| line description | 76 of 147 | 96.2% | 51.7% |
| line quantity | 79 of 147 | 100.0% | 53.7% |
| line unit_price | 79 of 147 | 100.0% | 53.7% |
| line net_amount | 79 of 147 | 100.0% | 53.7% |

Run again with `python scripts/evaluate.py --fresh`.
