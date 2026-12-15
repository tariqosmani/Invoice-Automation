# Invoice Processing Automation

Process supplier invoices from upload or IMAP, reconcile them against purchasing records, and review exceptions before handing them off to accounting.

## Run the synthetic demo

Install the project once with Python 3.12 or newer, then launch the demo with one command.

```sh
python -m pip install -e ".[dev]"
python scripts/seed_demo.py
```

Open [the demo review screen](http://127.0.0.1:8765/review). The browser opens directly to a read-only invoice list with five fictional invoices, three purchase orders, and four goods receipts. Try **Demo Studio Goods** for a receipt shortage, **DEMO-1002** for a successful match, and **Dashboard** for the overview.

Each run seeds a fresh SQLite database and creates synthetic invoice PDFs in a separate temporary directory. The demo ignores the project's `.env` and inherited application configuration. It uses the embedded invoice XML and runs without API keys, a model, Redis, email, webhooks, Airtable, or Xero. Stop the server with Ctrl+C. Use `--port` to change the loopback port or `--seed-only` to create the sample database without serving it.

[60-second video walkthrough](docs/DEMO_WALKTHROUGH.md)

### Demo screenshots

**Invoice inbox**

![Synthetic invoice list with two completed invoices and three held invoices](docs/screenshots/invoice-list.png)

**Invoice review**

![A synthetic invoice next to its receipt shortage, with 10 units billed and 4 received](docs/screenshots/invoice-review.png)

**Matched invoice**

![A synthetic invoice showing ordered, received, previously billed, and current quantities](docs/screenshots/matched-invoice.png)

**Operations dashboard**

![Synthetic operations dashboard with exception reasons and three-way match counts](docs/screenshots/dashboard.png)

## What works

| Capability | Behavior |
| --- | --- |
| Ingestion | Upload PDF, JPG, JPEG, PNG, TIFF, or supported XML through the API. The IMAP monitor ingests invoice attachments. An uploaded `.eml` is processed as one invoice from supported attachments. Upload messages with multiple invoices separately. |
| Extraction | UBL and CII XML and Factur-X PDFs with embedded CII are parsed directly. Ordinary PDFs and images use the configured vision model. This workspace uses a free NVIDIA vision model (Nemotron VL) through a custom OpenAI-compatible endpoint. |
| Three-way matching | For receipt-required purchase orders, compare each billed line with the order and recorded deliveries. Partial receipts add together, and previously billed units reduce the available quantity. The default tolerances are 0% for quantity and 5% for unit price. |
| Holds and review | Review the source alongside extracted fields and line items. Holds show the reason, including receipt shortages, pricing discrepancies, duplicate invoices, changed bank details, and totals that fail validation. Saving a review rechecks matching after a receipt is recorded. |
| Exception agent | On a held invoice, **Investigate** explains why it is held, shows the evidence and proposes a fix. A named reviewer applies or rejects the fix, and can open a drafted supplier email in their own email app. The agent only reads and nothing is sent automatically ([details](docs/AGENT.md)). |
| Account coding | Suggests a ledger account per line from earlier confirmed invoices of the same vendor, with a confidence. A reviewer's confirmation becomes new learning data and is used for Xero. |
| Reporting and export | The dashboard shows processing and approval metrics, hold reasons, and three-way match counts. The API also provides spend analytics and CSV/JSON export. |
| Optional integrations | Configure signed webhooks, email approvals, or Airtable and Xero delivery as needed. The demo disables external delivery. |

Folder watching is planned. Use the upload API or IMAP for ingestion today.

The [synthetic extraction benchmark](docs/ACCURACY.md) reported **99.3% field precision and 99.3% field recall** on 22 invoices across four languages using the model named in that report. Those figures describe that synthetic vision benchmark.

## Run the application

Use [the environment template](.env.example) to configure your own database, storage, secret and admin settings. Configure the vision provider only if you plan to process PDF or image invoices that require it. Keep instance credentials in private configuration.

For local development, configure a SQLite URL with the `sqlite+aiosqlite` driver and set `RUN_PIPELINE_INLINE=true`. For a queued setup, configure PostgreSQL and Redis, leave inline mode off, and start a Celery worker. The repository includes a Docker Compose setup for the API, worker, scheduler, PostgreSQL, and Redis.

```sh
python -m alembic upgrade head
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open [the review screen](http://127.0.0.1:8000/review) with an API key from your instance. See [Swagger UI](http://127.0.0.1:8000/docs) for the complete API. The demo is a separate server on port 8765.

## API entry points

| Method | Endpoint | Purpose |
| --- | --- | --- |
| POST | `/api/v1/invoices/upload` | Upload one invoice |
| POST | `/api/v1/invoices/upload/batch` | Upload several invoices |
| GET | `/api/v1/invoices` | Filter and list invoices |
| GET | `/api/v1/invoices/{id}` | Inspect extraction, risk flags, and match results |
| PATCH | `/api/v1/invoices/{id}/review` | Save corrections and recheck an invoice |
| GET | `/api/v1/invoices/stats` | Read operations metrics and spend analytics |
| POST | `/api/v1/purchase-orders` | Create a PO, including whether a receipt is required |
| POST, GET | `/api/v1/purchase-orders/{id}/receipts` | Record or list partial goods receipts |
| GET | `/api/v1/exports/csv`, `/api/v1/exports/json` | Export invoice data |

See the [dashboard formulas](docs/DASHBOARD.md), [risk checks](docs/RISK_CHECKS.md), and [exception agent workflow](docs/AGENT.md) for more detail.

## Development checks

```sh
python -m pytest
python -m ruff check .
python -m ruff format --check .
```

## License

MIT
