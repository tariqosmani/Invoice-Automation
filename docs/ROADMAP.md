# Roadmap: research and features

Researched 2026-12-14. Codex tasks for everything here are in [CODEX_TASKS.md](CODEX_TASKS.md).

## Decisions (2026-12-14)

- Generic webhooks stay.
- **The AI agent handles only held invoices.** Normal invoices run through fixed code. The agent suggests; code enforces the money rules and a person approves. Give it more steps only after it proves reliable.

## What the market does

Most sources are vendor blogs, so treat their numbers as rough.

| Area | What products offer | Us today |
|------|---------------------|----------|
| Capture | Email, upload and portal intake; line-level extraction ([Corpay](https://www.corpay.com/en-CHI/resources/blog/features-to-look-for-ap-automation-tools)) | Upload and email; extraction loses fields |
| Matching | PO **and goods receipt**, with tolerances | PO only, no receipts |
| Approvals | Configurable routing, delegation, escalation | One approver, one threshold |
| Fraud | Near-duplicate detection, bank-change verification, held payments, audit of before/after values ([Corpay](https://www.corpay.com/en-GB/resources/blog/ap-automation-fraud-controls-evaluation), [Bill](https://www.bill.com/learning/duplicate-payments)) | None working |
| Coding | Suggests the ledger account ([Ramp](https://ramp.com/blog/accounts-payable/best-accounts-payable-automation-software)) | Fixed sales account |
| AI agents | Exception handling and supplier messages are fast-growing uses ([Forrester](https://www.forrester.com/blogs/top-agentic-ai-use-cases-for-ap-automation-in-2026/)) | None |
| E-invoicing | Structured XML invoices are becoming mandatory: Belgium 2026, France Sept 2026, Germany 2027, UAE 2027, EU cross-border 2030 ([overview](https://www.lasernetgroup.com/news-blogs/complete-guide-to-2026-and-2027-einvoicing-mandates/)); check official sources | PDF and images only |
| Metrics | Touchless rate, exception rate, cycle time, cost per invoice ([Quadient](https://www.quadient.com/en-us/blog/ap-automation-benchmark-2026)) | Spend totals only |

Reported exception rates run from about 9% (best teams) to about 22% (average), so handling exceptions well matters more than extracting the easy invoices.

## Status (2026-12-15)

Features F1 to F9 are built.

Still open from the old README claims: folder watch (planned), webhook signing secret (check it is used), and one invoice per `.eml` upload.

## Features

| # | Feature | Status |
|---|---------|--------|
| F1 | Accuracy report | Done, 99.3% precision and recall on 22 synthetic invoices |
| F2 | Review screen | Done |
| F3 | Risk checks | Done |
| F4 | Dashboard | Done |
| F5 | Exception agent: investigate, apply an approved fix, draft supplier emails | Done, a person sends and approves |
| F6 | Account coding suggestions | Done |
| F7 | E-invoice input (UBL, CII, Factur-X) | Done |
| F8 | Real 3-way matching with goods receipts and tolerances | Done |
| F9 | Demo package | Done (`python scripts/seed_demo.py`) |

## Ideas for later

- Approval routing: several approvers, delegation, escalation.
- Folder watch for ingestion.
- Let the agent handle more steps, only after it proves reliable.
- Read the webhook signing secret, or remove the setting.

## Not recommended now

- **Sending payments:** moves real money and brings regulation.
- **Supplier portal, many ERP connectors:** large, and add little to a portfolio.
- **Training your own OCR model:** the vision model already does this.
