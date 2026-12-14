# CLAUDE.md

Instructions for AI coding agents (Claude Code, and Codex via `AGENTS.md`). This is the single source of truth: change this file, not `AGENTS.md`.

## What this project is

Invoice processing automation. A supplier invoice (PDF or image, uploaded or emailed) is turned into images, read by an AI vision model, checked, matched to vendors and purchase orders, then sent to Airtable, Xero or a webhook.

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
- `xero_auth_cli.py` needs the API running and the `XERO_API_KEY` environment variable.
- Celery (needs Redis): `celery -A app.workers.invoice_worker.celery_app worker --loglevel=info`
- CI (GitHub Actions) runs ruff, the tests and a Docker build.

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
- `init_db()` creates missing tables only; it does not change existing ones. Use Alembic for schema changes (`001` → `002` → `003` → `004` → `005` → `006`).
- Xero push needs `invoice.organization_id` to match the credential (default is the all-zero UUID).
- `xero-python` 15: register both token getter and saver, include `scope` in the token, use `date` objects and SDK enums.
- Tests use a temporary SQLite database, mock Celery and bypass API key auth (`tests/conftest.py`).

## Known bugs (found 2026-12-14, not fixed yet)

Remove each line when it is fixed. Tests pass despite these, because they do not cover them. Task list: `docs/CODEX_TASKS.md`; features: `docs/ROADMAP.md`.

11. 34-line invoices got no usable answer, likely the 4096-token reply limit. Limit raised to 16384; not yet confirmed with the real model (`python scripts/evaluate.py --fresh`).
