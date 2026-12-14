# CLAUDE.md

Instructions for AI coding agents (Claude Code, and Codex via `AGENTS.md`). This is the single source of truth: change this file, not `AGENTS.md`.

## What this project is

Invoice processing automation. A supplier invoice (PDF or image, uploaded or emailed) is turned into images, read by an AI vision model, checked, matched to vendors and purchase orders, then sent to Airtable, Xero, n8n or a webhook.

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
docs/            pipeline, database, Xero, changelogs, n8n workflow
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

- `xero_auth_cli.py` needs the API running and the `XERO_API_KEY` environment variable.
- Celery (needs Redis): `celery -A app.workers.invoice_worker.celery_app worker --loglevel=info`
- CI (GitHub Actions) runs ruff and a Docker build only. It does not run the tests, so run them locally.

## This machine

- No Docker, WSL or Redis. Run the API with uvicorn and SQLite (`data/invoice_dev.db`, set in `.env`).
- `RUN_PIPELINE_INLINE` is declared in `app/config.py` but no code reads it. Uploads still call Celery `.delay()`.

## Configuration

`.env` (never commit or print it); all options are in `.env.example`.

- AI extraction uses `LLM_PROVIDER=custom` with a Qwen VL model, not Claude. README text saying Claude is out of date for this setup.
- Xero is a Desktop (PKCE) app: no client secret needed, redirect `http://localhost:18080/xero-callback`, scopes `offline_access accounting.invoices accounting.contacts`.

## Owner's rules

- Never delete files. Move things that are no longer needed into `archive/`.
- Keep the project root clean: new scripts go in `scripts/`, new documents in `docs/`.
- Invoices the owner hands over go to Airtable without asking.
- Xero target is the **SAIW** organisation, never "Demo Company". Do not push `needs_review` invoices.
- Do not commit or push unless asked.

## Code notes

- Async SQLAlchemy: load relationships with `selectinload()`. A lazy load raises an error.
- UUID primary keys. SQLite stores them as 32 hex characters without dashes, and datetimes without timezone.
- `init_db()` creates missing tables only; it does not change existing ones. Use Alembic for schema changes (`001` → `002` → `003`).
- Xero push needs `invoice.organization_id` to match the credential (default is the all-zero UUID).
- `xero-python` 15: register both token getter and saver, include `scope` in the token, use `date` objects and SDK enums.
- Tests use a temporary SQLite database, mock Celery and bypass API key auth (`tests/conftest.py`).

## Known bugs (found 2026-12-14, not fixed yet)

Remove each line when it is fixed. Tests pass despite these, because none runs the pipeline.

1. `workers/invoice_worker.py`: `_get_invoice` returns an invoice from a closed session, so final status is never saved (invoices stay `pending`).
2. Same file: Airtable and n8n helpers call `asyncio.run()` inside a running loop, so they never run. Xero is skipped because status is not yet `done`.
3. Same file: payment terms and approval steps fail on a lazy load.
4. `services/extractor.py`: `EXTRACTION_SCHEMA` is never sent to the model, so field names do not match and data is lost.
5. Errors (500) on invoice stats, review with corrections, and webhook settings.
6. `services/xero_client.py`: supplier bills are sent as sales invoices (`ACCREC`; should be `ACCPAY`). Fix before any Xero push.
7. `services/email_monitor.py`: never commits, so invoices from the Celery email check are lost.
8. `/storage` is served without login.
9. Duplicate detection is never called; the vendor name filter is missing a join; Celery beat uses queues no worker reads.
