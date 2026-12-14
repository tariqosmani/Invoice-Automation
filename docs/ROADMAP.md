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

## Claimed in the README but not true yet

Fix these or remove the claim before showing the project to anyone:
duplicate detection, "3-way" matching (it is 2-way), folder watch, `.eml` upload, webhook signing secret (accepted, never used), "Claude" (your setup runs Qwen).

## Features to add

Ordered by portfolio value for the effort. Portfolio value is my judgment; I found no source on what employers or clients look for.

| # | Feature | Why it impresses | Size |
|---|---------|------------------|------|
| F1 | **Accuracy report**: per-field precision and recall on labelled sample invoices ([method](https://arxiv.org/html/2510.15727v1)) | Real numbers instead of "AI-powered" | M |
| F2 | **Review screen**: document beside extracted fields, with confidence, correct, approve | The part people can see in a demo | L |
| F3 | **Risk checks**: duplicates, changed bank details, unusual amounts; blocks approval and Xero | Protects money; strong business story | M |
| F4 | **Dashboard**: touchless rate, hold reasons, processing time, AI cost per invoice | Shows business thinking | S |
| F5 | **Exception agent**: investigates held invoices (vendor, PO, history), proposes a fix and drafts the supplier email; a human approves | Practical agentic AI | M |
| F6 | **Account coding suggestions** learned from past corrections per vendor | The system improves with use | M |
| F7 | **E-invoice input** (UBL, CII, Factur-X), parsed without AI | Current topic, few portfolio projects have it | M |
| F8 | **Real 3-way matching** with goods receipts and tolerances | Shows accounting knowledge | M |
| F9 | **Demo package**: fake data, screenshots, short video, honest README | Without it nobody sees the rest | S |

## Not recommended now

- **Sending payments:** moves real money and brings regulation.
- **Supplier portal, many ERP connectors:** large, and add little to a portfolio.
- **Training your own OCR model:** the vision model already does this.

## Order

1. Fixes: tasks 0 to 7.
2. Proof: F1, F2.
3. Value: F3, F4, F5.
4. Depth: F6, F7, F8.
5. Publish: F9.
