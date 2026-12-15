# CLAUDE.md

Instructions for AI coding agents (Claude Code, and Codex via `AGENTS.md`). This is the single source of truth: change this file, not `AGENTS.md`.

## What this project is

Invoice processing automation. UBL and CII XML and the embedded CII XML in Factur-X PDFs are read directly. Ordinary PDFs and images go through vision extraction. Both feed the same checks, matching, review and delivery workflow.

Stack: Python 3.12, FastAPI, async SQLAlchemy, Celery + Redis, Alembic, SQLite (local) / PostgreSQL (server).

## Folders

```
app/
  main.py, config.py, database.py
  models/        SQLAlchemy models
  schemas/       Pydantic models (all in __init__.py)
  routers/       API endpoints
  services/      business logic (extractor, validator, airtable_sync, xero_sync, ...)
  core/          storage, LLM client, auth, redis, OCR
  workers/       invoice_worker.py: the processing pipeline and Celery tasks
  migrations/    Alembic
tests/           pytest
scripts/         tools run by hand (email processor, Xero login)
docs/            pipeline, database, Xero, changelogs
data/            local SQLite database and sample invoices (not in Git)
storage/         uploaded invoice files (not in Git, served publicly at /storage)
archive/         old scripts, debug output, old docs (not in Git, do not run or import)
```

## Commands (PowerShell, from the project root)

```powershell
pip install -e ".[dev]"
python -m pytest
python -m ruff check .
python -m ruff format --check .
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
python scripts/run_email_processor.py
python scripts/xero_auth_cli.py
```

- The review screen is at `http://127.0.0.1:8000/review` and asks for an API key.
- Run `python scripts/seed_demo.py` for the isolated, read-only demo at `http://127.0.0.1:8765/review`. Use this demo for screenshots and recordings.
- `xero_auth_cli.py` needs the API running and the `XERO_API_KEY` environment variable.
- Celery (needs Redis): `celery -A app.workers.invoice_worker.celery_app worker --loglevel=info`
- CI (GitHub Actions) runs ruff, the tests and a Docker build.

## This machine

- No Docker, WSL or Redis. Run the API with uvicorn and SQLite (`data/invoice_dev.db`, set in `.env`).
- Set `RUN_PIPELINE_INLINE=true` to process uploads and webhook deliveries without Celery. The standalone email processor enables inline mode for its own process.

## Configuration

`.env` (never commit or print it); all options are in `.env.example`.

- This workspace uses `LLM_PROVIDER=custom` with a free NVIDIA Nemotron VL model (OpenRouter) for vision extraction, not Qwen or Claude.
- Include `xml` if overriding `ALLOWED_EXTENSIONS`. Synthetic upload samples live in `tests/fixtures/einvoices/`. The hybrid PDF is an extraction fixture. Conformance certification is outside the pipeline's scope.
- Three-way matching uses `PO_QUANTITY_TOLERANCE_PCT` (default 0%) and `PO_PRICE_TOLERANCE_PCT` (default 5%). Set `requires_receipt: true` when creating a goods PO. Record partial deliveries with `POST /api/v1/purchase-orders/{po_id}/receipts` using `receipt_number`, `received_on`, and `lines` with one-based `po_line_number` and `quantity`. Recording a receipt also enables three-way matching for that order. Save the invoice review to recheck after recording a receipt.
- Xero is a Desktop (PKCE) app: no client secret needed, redirect `http://localhost:18080/xero-callback`, scopes `offline_access accounting.invoices accounting.contacts`.

## Owner's rules

- Never delete files. Move things that are no longer needed into `archive/`.
- Keep the project root clean: new scripts go in `scripts/`, new documents in `docs/`.
- Airtable is off for now (decided 2026-12-14): its keys are commented out in `.env`. When the owner turns it back on, invoices the owner hands over go to Airtable without asking. Approval emails are not needed for now.
- Xero: pushing to **SAIW** is paused because the Xero trial ended (decided 2026-12-14). Until the owner says otherwise, push only fake test invoices, and only to "Demo Company". Real invoices never go to Demo Company. When SAIW resumes: push automatically, without waiting for approval. Never push `needs_review` or rejected invoices.
- Do not commit or push unless asked.
- n8n was removed (decided 2026-12-14): do not add it back. Generic webhooks stay. The workflow should become agentic.

## Code notes

- Async SQLAlchemy: load relationships with `selectinload()`. A lazy load raises an error.
- Risk flags (`services/risk.py`) hold an invoice until a named person clears them. Anything that approves or pushes an invoice must check `open_flags()`. See `docs/RISK_CHECKS.md`.
- The exception agent (`services/agent.py`, `docs/AGENT.md`) only reads. Keep its tools read-only and without arguments.
- Dashboard formulas: `docs/DASHBOARD.md`. Approval time comes from the `approval` log entry, so every new approval path must write one.
- UUID primary keys. SQLite stores them as 32 hex characters without dashes, and datetimes without timezone.
- `init_db()` creates missing tables only. Use Alembic to apply schema changes through revision `010`.
- Xero push needs `invoice.organization_id` to match the credential (default is the all-zero UUID).
- `xero-python` 15: register both token getter and saver, include `scope` in the token, use `date` objects and SDK enums.
- Tests use a temporary SQLite database, mock Celery and bypass API key auth (`tests/conftest.py`).

## Task list and roadmap

See [Codex tasks](docs/CODEX_TASKS.md) and the [feature roadmap](docs/ROADMAP.md).
