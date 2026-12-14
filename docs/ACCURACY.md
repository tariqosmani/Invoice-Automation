# Extraction accuracy

Measured 2026-12-14 with `nvidia/nemotron-3.5-super-vl:free` on 22 of 22 synthetic invoices (English, German, French, Spanish; PDF, PNG and simulated scans).
Synthetic invoices are cleaner than real ones, so expect lower numbers in real use.

- **Precision:** of the values the model returned, how many are correct.
- **Recall:** of the values on the invoice, how many the model returned correctly.
- Invoices with no usable answer count against recall.

**Overall:** precision 98.9%, recall 76.5%.
**Invoices with no usable answer:** 1.
**Average time:** 24.0 s per invoice.
**Average tokens:** 8507 per invoice.

| Field | Correct | Precision | Recall |
|-------|---------|-----------|--------|
| invoice_number | 21 of 22 | 100.0% | 95.5% |
| invoice_type | 21 of 22 | 100.0% | 95.5% |
| issue_date | 21 of 22 | 100.0% | 95.5% |
| due_date | 21 of 22 | 100.0% | 95.5% |
| currency | 21 of 22 | 100.0% | 95.5% |
| po_number | 14 of 15 | 100.0% | 93.3% |
| vendor_name | 21 of 22 | 100.0% | 95.5% |
| vendor_tax_id | 20 of 22 | 95.2% | 90.9% |
| vendor_bank_iban | 10 of 11 | 100.0% | 90.9% |
| customer_name | 21 of 22 | 100.0% | 95.5% |
| subtotal | 21 of 22 | 100.0% | 95.5% |
| tax_total | 21 of 22 | 100.0% | 95.5% |
| grand_total | 21 of 22 | 100.0% | 95.5% |
| line description | 107 of 147 | 94.7% | 72.8% |
| line quantity | 113 of 147 | 100.0% | 76.9% |
| line unit_price | 113 of 147 | 100.0% | 76.9% |
| line net_amount | 68 of 147 | 100.0% | 46.3% |

Run again with `python scripts/evaluate.py --fresh`.
