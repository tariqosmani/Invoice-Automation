# Extraction accuracy

Measured 2026-12-15 with `nvidia/nemotron-3.5-super-vl:free` on 22 of 22 synthetic invoices (English, German, French, Spanish; PDF, PNG and simulated scans).
Synthetic invoices are cleaner than real ones, so expect lower numbers in real use.

- **Precision:** of the values the model returned, how many are correct.
- **Recall:** of the values on the invoice, how many the model returned correctly.
- Invoices with no usable answer count against recall.

**Overall:** precision 99.3%, recall 99.3%.
**Invoices with no usable answer:** 0.
**Average time:** 30.7 s per invoice.
**Average tokens:** 7731 per invoice.

| Field | Correct | Precision | Recall |
|-------|---------|-----------|--------|
| invoice_number | 22 of 22 | 100.0% | 100.0% |
| invoice_type | 22 of 22 | 100.0% | 100.0% |
| issue_date | 22 of 22 | 100.0% | 100.0% |
| due_date | 22 of 22 | 100.0% | 100.0% |
| currency | 22 of 22 | 100.0% | 100.0% |
| po_number | 15 of 15 | 100.0% | 100.0% |
| vendor_name | 22 of 22 | 100.0% | 100.0% |
| vendor_tax_id | 21 of 22 | 95.5% | 95.5% |
| vendor_bank_iban | 9 of 11 | 81.8% | 81.8% |
| customer_name | 22 of 22 | 100.0% | 100.0% |
| subtotal | 22 of 22 | 100.0% | 100.0% |
| tax_total | 22 of 22 | 100.0% | 100.0% |
| grand_total | 22 of 22 | 100.0% | 100.0% |
| line description | 144 of 147 | 98.0% | 98.0% |
| line quantity | 147 of 147 | 100.0% | 100.0% |
| line unit_price | 147 of 147 | 100.0% | 100.0% |
| line net_amount | 147 of 147 | 100.0% | 100.0% |

Run again with `python scripts/evaluate.py --fresh`.
