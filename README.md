# 📄 Invoice Processing Automation System

[![CI](https://github.com/tariqosmani/Invoice-Automation/actions/workflows/ci.yml/badge.svg)](https://github.com/tariqosmani/Invoice-Automation/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.12-blue)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)

AI-powered invoice processing that handles **any kind of invoice** automatically — PDFs, scanned images, digital invoices — extracting structured data with an AI vision model (Claude, OpenAI or any OpenAI-compatible endpoint) and processing them through a complete pipeline from ingestion to export.

## ✨ Features

### 🆕 New
- **🖥️ Review Screen** — `/review`: the document beside editable fields, low-confidence highlighting, hold reasons, processing log, approve and reject
- **🛡️ Risk Checks** — Same file, same invoice number, similar invoice, changed bank details, unusual amount and wrong totals hold the invoice until a named person clears it ([details](docs/RISK_CHECKS.md))
- **📉 Operations Dashboard** — Touchless rate, exception rate, hold reasons, time to approval, AI tokens and estimated cost ([formulas](docs/DASHBOARD.md))
- **🔎 Exception Agent** — On a held invoice, press **Investigate** to get why it is held, the evidence, a proposed fix and a confidence. It only reads ([details](docs/AGENT.md)). Tested with a fake model; not yet run with a real one
- **🎯 Accuracy Report** — Precision and recall on 22 synthetic invoices in four languages ([results](docs/ACCURACY.md))

### Core
- **🤖 AI Extraction** — Reads invoice layouts without training
- **📎 Multi-Format Support** — PDF, JPG, PNG, TIFF, email attachments (.eml)
- **📤 Ingestion** — Upload through the API, or email monitoring (IMAP)
- **🔑 API Key Authentication** — Per-client keys, stored as SHA-256 hashes, with rate limiting when Redis is used
- **✅ Approval Workflow** — Email approve/reject links with audit trail; auto-approve below a set amount
- **📋 PO Matching** — Match against purchase orders and flag line differences (no goods receipts yet)
- **🏢 Vendor Matching** — Fuzzy match against a vendor master list (rapidfuzz, 80% or more)
- **📅 Due Date Tracking** — Payment terms, overdue invoices, reminders
- **🎯 Webhooks** — Signed, with 5 retries and a dead-letter queue
- **📊 Xero and Airtable Sync** — Optional, off unless configured
- **📈 Spend Analytics** — Monthly spend, top vendors, currency breakdown
- **📥 CSV/JSON Export**
- **🐳 Docker Ready** — Docker Compose setup

## 💡 Why This Project

Finance teams waste thousands of hours manually keying invoice data into ERP systems, with error rates that compound across AP workflows. This system replaces that with a single upload (or email forward) that goes from raw document to structured, validated, and synced data — ready for payment, audit, or export. Built with async Python and Celery, it scales from a single-tenant deployment to a multi-org service without re-architecture.

## 🏗️ Architecture

```mermaid
flowchart LR
    subgraph Ingestion["📥 Ingestion"]
        A1[Upload API] --> A2[Validate]
        A3[Email Monitor] --> A2
    end

    subgraph Processing["⚙️ Processing Pipeline"]
        B[Preprocess<br/>PDF→Images / OCR] --> C[AI Extraction<br/>Vision model]
        C --> D[Validation<br/>Math + Confidence + Dup]
        D --> E{Confidence<br/>≥ 0.85?}
        E -->|Yes| F[Save to DB<br/>extracted_data + line_items]
        E -->|No| G[Flag for Review]
        F --> H[Vendor Matching<br/>Fuzzy Match ≥80%]
        H --> I[PO Matching<br/>Discrepancy Detection]
        I --> J[Payment Terms<br/>Parsing + Due Date]
        J --> K[Approval Workflow<br/>Token-based Email]
    end

    subgraph Output["📬 Output & Sync"]
        L[Webhook Delivery<br/>5 Retries + Dead Letter]
        M[Airtable Sync]
        O[Xero Sync<br/>OAuth PKCE]
    end

    Ingestion --> Processing
    Processing --> Output

    style E fill:#f9f,stroke:#333,stroke-width:2px
    style G fill:#f96,stroke:#333,stroke-width:2px
```

## 🚀 Quick Start

### Prerequisites
- Python 3.12+
- Docker & Docker Compose (for containerized setup)
- An API key for a vision model (Anthropic, OpenAI or compatible)

### Local Development

```bash
# Clone and install
cd invoice-processor
pip install -e ".[dev]"

# Copy environment config
cp .env.example .env
# Edit .env — set your ANTHROPIC_API_KEY

# Start dependencies (Postgres + Redis)
docker compose up postgres redis -d

# Run database migrations
alembic upgrade head

# Start the API
uvicorn app.main:app --reload

# In another terminal, start the worker
celery -A app.workers.invoice_worker.celery_app worker --loglevel=info

```

### Docker (Full Stack)

```bash
# Copy and configure
cp .env.example .env
# Edit .env — set your ANTHROPIC_API_KEY

# Start everything
docker compose up -d

# Check health
curl http://localhost:8000/health
```

## 🚢 Deployment (Railway.app)

This project can be deployed on Railway.app with minimal configuration.

### Steps

1. **Push to GitHub** — Ensure your repository is hosted on GitHub
2. **Create a Railway project** — From the Railway dashboard, click "New Project" → "Deploy from GitHub repo"
3. **Select your repo** — Choose `Invoice-Automation` (or your fork)
4. **Set environment variables** — In the Railway dashboard → your project → Variables tab, add:

   | Variable | Value |
   |----------|-------|
   | `DATABASE_URL` | Railway-provided PostgreSQL connection string (Railway auto-provisions this) |
   | `REDIS_URL` | Railway-provided Redis connection string (add Redis plugin first) |
   | `ANTHROPIC_API_KEY` | Your Claude API key |
   | `ADMIN_API_KEY` | A strong random string for API authentication |
   | `SECRET_KEY` | A strong random string |
   | `STORAGE_BACKEND` | `local` (or configure S3) |

5. **Add plugins** — From Railway dashboard:
   - Add **PostgreSQL** plugin (version 15+)
   - Add **Redis** plugin (version 7+)

6. **Configure start commands** — Railway uses the `Dockerfile` and `docker-compose.yml` in your repo. If using Docker Compose, set the deploy mode to "Docker Compose" in Railway settings. Railway will automatically:
   - Build the Docker image from your Dockerfile
   - Run database migrations (`alembic upgrade head` runs on startup)
   - Start the API server and Celery worker containers

7. **Deploy** — Railway auto-deploys when you push to your default branch

### Health Check

Once deployed, verify the service:

```bash
curl https://your-app-name.railway.app/health
```

## 📚 API Reference

### Invoices

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/api/v1/invoices/upload` | Upload a single invoice |
| `POST` | `/api/v1/invoices/upload/batch` | Upload multiple invoices |
| `GET` | `/api/v1/invoices` | List invoices (filter, sort, paginate) |
| `GET` | `/api/v1/invoices/stats` | Dashboard stats + spend analytics (monthly trends, top vendors, currency breakdown) |
| `GET` | `/api/v1/invoices/{id}` | Get invoice detail + extracted data |
| `GET` | `/api/v1/invoices/{id}/file` | Download the original file with an API key |
| `PATCH` | `/api/v1/invoices/{id}/review` | Human review — correct extracted fields |
| `POST` | `/api/v1/invoices/{id}/reprocess` | Re-run full processing pipeline |
| `DELETE` | `/api/v1/invoices/{id}` | Delete invoice + stored file |
| `GET` | `/api/v1/invoices/{id}/log` | Processing audit log |
| `POST` | `/api/v1/invoices/{id}/investigate` | Ask the exception agent about a held invoice |
| `POST` | `/api/v1/invoices/{id}/flags/{flag_id}/clear` | Clear a risk flag, with your name |
| `POST` | `/api/v1/invoices/{id}/approve` | Approve |
| `POST` | `/api/v1/invoices/{id}/reject` | Reject |

### Exports

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/v1/exports/csv` | Export invoices as CSV |
| `GET` | `/api/v1/exports/json` | Export invoices as JSON |

### Purchase Orders

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/api/v1/purchase-orders` | Create purchase order |
| `GET` | `/api/v1/purchase-orders` | List purchase orders |
| `GET` | `/api/v1/purchase-orders/{id}` | Get purchase order |

### Vendors

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/api/v1/vendors` | Create vendor master record |
| `GET` | `/api/v1/vendors` | List vendors |
| `GET` | `/api/v1/vendors/{id}` | Get vendor |
| `PATCH` | `/api/v1/vendors/{id}` | Update vendor |

### Approvals

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/v1/approvals/{token}/approve` | Show the approval confirmation page |
| `GET` | `/api/v1/approvals/{token}/reject` | Show the rejection confirmation page |
| `POST` | `/api/v1/approvals/{token}/approve` | Confirm approval with the email token |
| `POST` | `/api/v1/approvals/{token}/reject` | Confirm rejection with the email token |

### Webhooks

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/v1/settings/webhook` | Get webhook configuration |
| `POST` | `/api/v1/settings/webhook` | Configure webhook URL and events |
| `GET` | `/api/v1/settings/webhook/deliveries` | Webhook delivery history |

Set `secret` when configuring a webhook to receive an `X-Webhook-Signature` header containing `sha256=` followed by the hex HMAC-SHA256 of the raw request body.

### Integrations

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/v1/integrations/xero/connect` | Start Xero OAuth PKCE flow (returns auth URL) |
| `POST` | `/api/v1/integrations/xero/callback` | Submit Xero auth code + PKCE verifier |
| `GET` | `/api/v1/integrations/xero/status` | Check Xero connection status |

### Admin

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/api/v1/admin/keys` | Create a new API key (admin) |
| `GET` | `/api/v1/admin/keys` | List all API keys (admin) |
| `PATCH` | `/api/v1/admin/keys/{id}/deactivate` | Deactivate an API key (admin) |

### System

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/health` | Health check |

## 📊 Airtable Sync

Processed invoice data is automatically pushed to Airtable tables right after extraction. This replaces the traditional dashboard with a live, shareable view of your data.

### Tables

| Table | Description |
|-------|-------------|
| **Invoices** | One record per invoice — vendor, customer, totals, status |
| **Line Items** | Individual line items linked by Invoice ID |

### Setup

1. Create an Airtable base with **Invoices** and **Line Items** tables
2. Add the corresponding fields (the service auto-maps all extraction fields)
3. Configure in `.env`:

```env
AIRTABLE_API_KEY=pat-your-api-key
AIRTABLE_BASE_ID=appYourBaseId
AIRTABLE_SYNC_ENABLED=true
```

## 💳 Xero Integration

The system can automatically push fully processed invoices to Xero for accounting integration.

### How It Works

Xero integration uses the OAuth PKCE (Proof Key for Code Exchange) flow, designed for Xero's Desktop app type. The user connects their Xero organisation once via a browser-based authorization flow, and tokens are automatically refreshed without further interaction. This means no client secret is needed — only a Xero client ID.

Once connected, every invoice that completes the full processing pipeline (status `done`) is pushed to the connected Xero organisation with the following data:

| Field | Maps To |
|-------|---------|
| Invoice number | `invoice_id` / system-generated number |
| Vendor | Contact (created or matched) |
| Line items | LineItem objects with description, quantity, unit amount, tax |
| Subtotal, tax, total | Invoice totals |
| Currency | Invoice currency (ISO code) |
| Due date | Due date parsed from payment terms |

### Setup

```env
XERO_CLIENT_ID=your-xero-client-id
XERO_ENABLED=true
XERO_REDIRECT_URI=https://your-app.com/api/v1/integrations/xero/callback
```

The connection flow:

1. Navigate to `/api/v1/integrations/xero/connect` — returns a Xero authorization URL
2. Authorize in your browser and copy the authorization code
3. Submit the code to `/api/v1/integrations/xero/callback` with the PKCE verifier
4. Verify connection at `/api/v1/integrations/xero/status`
5. Subsequent processed invoices push to Xero automatically

## 🔧 Configuration

Key environment variables (see `.env.example` for all options):

### Core

| Variable | Description | Default |
|----------|-------------|---------|
| `DATABASE_URL` | PostgreSQL connection string (async) | `postgresql+asyncpg://postgres:postgres@localhost:5432/invoice_processor` |
| `REDIS_URL` | Redis connection string | `redis://localhost:6379/0` |
| `SECRET_KEY` | Application secret key (used for token signing) | — |

### LLM / AI Extraction

| Variable | Description | Default |
|----------|-------------|---------|
| `ANTHROPIC_API_KEY` | Claude API key | — |
| `ANTHROPIC_MODEL` | Claude model for extraction | `claude-sonnet-5-20250601` |
| `LLM_PROVIDER` | LLM provider (anthropic, openai, custom) | `anthropic` |

### Processing

| Variable | Description | Default |
|----------|-------------|---------|
| `CONFIDENCE_THRESHOLD` | Minimum confidence score to auto-pass | `0.85` |
| `MAX_FILE_SIZE_MB` | Maximum uploaded file size in MB | `10` |
| `ALLOWED_EXTENSIONS` | Comma-separated list of allowed file extensions | `.pdf,.jpg,.jpeg,.png,.tiff,.tif,.eml` |

### Storage

| Variable | Description | Default |
|----------|-------------|---------|
| `STORAGE_BACKEND` | Storage backend (`local` or `s3`) | `local` |
| `STORAGE_PATH` | Path for local file storage | `./uploads` |

### Email Monitoring (IMAP)

| Variable | Description | Default |
|----------|-------------|---------|
| `EMAIL_HOST` | IMAP server hostname | — |
| `EMAIL_USERNAME` | IMAP username | — |
| `EMAIL_PASSWORD` | IMAP password | — |

### SMTP (Outgoing Email)

| Variable | Description | Default |
|----------|-------------|---------|
| `SMTP_HOST` | SMTP server hostname | — |
| `SMTP_PORT` | SMTP server port | `587` |
| `SMTP_USER` | SMTP username | — |
| `SMTP_PASS` | SMTP password | — |

### Approval Workflow

| Variable | Description | Default |
|----------|-------------|---------|
| `APPROVAL_THRESHOLD` | Minimum total to require approval (`0` = all invoices) | `0` |
| `APPROVAL_BASE_URL` | Base URL for approval links in emails | `http://localhost:8000` |
| `APPROVAL_RECIPIENT_EMAIL` | Default recipient for approval emails | — |

### Airtable

| Variable | Description | Default |
|----------|-------------|---------|
| `AIRTABLE_API_KEY` | Airtable personal access token | — |
| `AIRTABLE_BASE_ID` | Airtable base ID | — |
| `AIRTABLE_SYNC_ENABLED` | Enable automatic Airtable sync | `false` |

### Xero

| Variable | Description | Default |
|----------|-------------|---------|
| `XERO_CLIENT_ID` | Xero OAuth2 client ID | — |
| `XERO_CLIENT_SECRET` | Xero OAuth2 client secret | — |
| `XERO_ENABLED` | Enable Xero integration | `false` |
| `XERO_REDIRECT_URI` | OAuth redirect URI for Xero callback | — |

### Admin & Security

| Variable | Description | Default |
|----------|-------------|---------|
| `ADMIN_API_KEY` | Admin API key for admin endpoints (X-Admin-Key header) | — |

## 🧪 Testing

```bash
# Run all tests
pytest

# With coverage
pytest --cov=app --cov-report=term

# Run specific test file
pytest tests/test_api.py -v
```

Test patterns: SQLite via aiosqlite, Celery `.delay()` mocked, API key auth bypassed via `app.dependency_overrides`, database recreated per test.

## 📁 Project Structure

```
invoice-processor/
├── app/
│   ├── main.py                 # FastAPI app entry point, lifespan, exception handlers, health check
│   ├── config.py               # Settings (pydantic-settings): .env → Settings singleton
│   ├── database.py             # Async SQLAlchemy engine, session factory, Base, get_session
│   ├── models/                 # 13 SQLAlchemy models
│   │   ├── invoice.py          # Central entity — status, source, approval/PO/payment status
│   │   ├── extracted_data.py   # ~40 extraction fields (1:1 with Invoice)
│   │   ├── line_item.py        # Line items (1:N with Invoice): description, qty, price, tax
│   │   ├── extraction_confidence.py  # Per-field confidence + human corrections
│   │   ├── processing_log.py   # Audit trail — step, status, message, duration_ms
│   │   ├── organization.py     # Multi-tenant: name, email_config, webhook_url, settings
│   │   ├── api_key.py          # API key: key_hash, rate_limit, last_used_at, is_active
│   │   ├── approval_token.py   # Token-based approval: token, email, redeemed_at
│   │   ├── purchase_order.py   # PO master: po_number, vendor_name, line_items (JSON)
│   │   ├── po_match.py         # Match results + line-item discrepancies
│   │   ├── vendor.py           # Vendor master list with aliases (JSON)
│   │   ├── webhook_delivery.py # Delivery attempts: status, response_code, attempt_number
│   │   └── xero_credential.py  # Encrypted OAuth tokens, tenant_id, organization_id
│   ├── schemas/                # Pydantic request/response models
│   ├── routers/                # FastAPI route handlers
│   │   ├── invoices.py         # CRUD + upload + review + reprocess + stats
│   │   ├── exports.py          # CSV/JSON export
│   │   ├── webhooks.py         # Webhook config + delivery history
│   │   ├── approvals.py        # Approval tokens + purchase orders + vendors
│   │   ├── integrations.py     # Xero OAuth PKCE flow
│   │   └── admin.py            # API key management
│   ├── services/               # Business logic
│   │   ├── ingestion.py        # File validation, storage, dedup
│   │   ├── preprocessor.py     # PDF→images, OCR fallback
│   │   ├── extractor.py        # AI-powered extraction (vision model with structured schema)
│   │   ├── validator.py        # Cross-field math checks, confidence scoring, dup detection
│   │   ├── exporter.py         # CSV/JSON generation
│   │   ├── email_monitor.py    # IMAP inbox watching
│   │   ├── approval.py         # Token generation, approval emails, redemption
│   │   ├── po_matching.py      # PO matching + line item discrepancy detection
│   │   ├── vendor_matching.py  # Fuzzy vendor name matching (rapidfuzz, ≥80%)
│   │   ├── payment_terms.py    # Payment terms parsing (regex + LLM)
│   │   ├── risk.py             # Risk checks and holds
│   │   ├── dashboard.py        # Operations numbers and AI token records
│   │   ├── agent.py            # Read-only exception agent
│   │   ├── airtable_sync.py    # Push to Airtable tables
│   │   ├── xero_sync.py        # Push invoices to Xero (async token mgmt + OAuth)
│   │   └── xero_client.py      # xero-python SDK wrapper (sync, AccountingApi)
│   ├── core/                   # Infrastructure
│   │   ├── storage.py          # LocalStorage / S3Storage singleton
│   │   ├── ocr.py              # Tesseract OCR wrapper (fallback)
│   │   ├── llm_client.py       # Claude API client (also supports OpenAI/custom)
│   │   ├── auth.py             # API key auth + Redis rate limiting
│   │   └── redis.py            # Redis connection helper
│   ├── workers/
│   │   └── invoice_worker.py   # Celery: pipeline + beat schedule + webhook delivery
│   └── migrations/             # Alembic (env.py, script.py.mako, versions/)
├── tests/                      # Pytest test suite
├── scripts/                    # Email processor and Xero login tools
├── docs/                       # Pipeline, database, Xero, changelogs
├── data/                       # Local SQLite database and sample invoices (not in Git)
├── CLAUDE.md / AGENTS.md       # Instructions for AI coding agents
├── .github/workflows/
│   └── ci.yml                  # GitHub Actions: lint, docker build
├── docker-compose.yml          # Full stack orchestration
├── Dockerfile                  # Container build
└── pyproject.toml              # Project config & dependencies
```

## 🔄 Processing Pipeline

The full 12-step pipeline runs asynchronously in Celery workers. Steps 6–12 are non-fatal — individual failures log warnings without failing the invoice.

1. **Ingestion** — File validated for type and size, stored, and database record created
2. **Preprocessing** — PDF converted to PNG images; Tesseract OCR used as fallback for unreadable documents
3. **AI Extraction** — The configured vision model analyzes images with a structured extraction schema; returns ~30 header fields + line items + per-field confidence
4. **Validation** — Math cross-checks (subtotal + tax - discount ≈ grand_total), confidence scoring, duplicate detection
5. **Save** — Extracted data, line items, and confidence scores written to PostgreSQL
6. **Vendor Matching** — Fuzzy-match extracted vendor name against vendor master list (rapidfuzz, ≥80% threshold)
7. **PO Matching** — Match invoice against purchase orders by PO number or vendor; flag line-item quantity and price discrepancies
8. **Payment Terms Parsing** — Parse "Net 30", "2/10 Net 30" via regex + LLM; set due_date and payment_status
9. **Approval Workflow** — Generate approval token; send email with approve/reject links if above threshold (or if all invoices require approval)
10. **Webhook Delivery** — Fire configured webhook via Celery task with retry (5 attempts, exponential backoff, dead-letter queue, admin email alert on permanent failure)
11. **Airtable Sync** — Push invoice and line item data to Airtable tables
12. **Xero Sync** — Push fully processed invoices to connected Xero organisation (OAuth PKCE, auto-refresh tokens)

Invoices with overall confidence below 0.85 are set to `needs_review` status and queued for manual correction via the review endpoint.

## 🛣️ Upcoming Features

Planned, not built yet. Details in [docs/ROADMAP.md](docs/ROADMAP.md).

- [ ] **Apply the agent's fix** after a person approves it
- [ ] **Supplier email drafts** written by the agent, sent by a person
- [ ] **Account coding suggestions** learned from earlier confirmed invoices
- [ ] **E-invoices** (UBL, CII, Factur-X), read without AI
- [ ] **3-way matching** with goods receipts and tolerances
- [ ] **Demo package** with fake data and screenshots

## 📄 License

MIT
