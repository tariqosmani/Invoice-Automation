# A 60-second invoice walkthrough

Start the demo with `python scripts/seed_demo.py` and open [the local review screen](http://127.0.0.1:8765/review) in a fresh browser window. Record the browser tab so the capture stays on the synthetic demo. Use the screenshots below as cutaways if needed.

| Time | On screen | Narration |
| --- | --- | --- |
| 0–10 s | [Invoice list](screenshots/invoice-list.png). Point to **Done** and **Needs review**. | “These five fictional invoices show the same workflow a finance team sees. The inbox separates bills that passed the checks from bills that need attention.” |
| 10–27 s | Open **Demo Studio Goods**, invoice **DEMO-2001**. Point to the source PDF, the receipt hold, and the quantities. | “This PDF contains structured invoice data, so the pipeline reads it without a model. The supplier billed ten cartons, but only four were received. The invoice stays on hold and shows what’s missing.” |
| 27–43 s | Back to list. Open **DEMO-1002**. Point to the two receipts and quantity row in [the matched invoice](screenshots/matched-invoice.png). | “This invoice matches. Two deliveries account for twenty-four units. Eight were already billed. The five on this invoice fit the received quantity and match the order price.” |
| 43–60 s | Back to list, then open [Dashboard](screenshots/dashboard.png). Pause on the hold reasons and counts. | “The dashboard shows which invoices need attention and why, including duplicate bills, receipt shortages, and pricing discrepancies. The demo runs locally with synthetic data and external delivery disabled.” |
