# Xero Integration

Pushes processed invoices to Xero using OAuth 2.0 with PKCE (Desktop app).

> **Before enabling:** invoices are currently sent as sales invoices (`ACCREC`). Supplier bills should be `ACCPAY`. See Known bugs in [CLAUDE.md](../CLAUDE.md).

## Setup

1. In the [Xero Developer Portal](https://developer.xero.com/app/manage) create an app of type **Desktop**. An existing Web app cannot be converted.
2. Redirect URI: `http://localhost:18080/xero-callback`. It must match `.env` exactly.
3. In `.env`:

```ini
XERO_ENABLED=true
XERO_CLIENT_ID=your_client_id
XERO_REDIRECT_URI=http://localhost:18080/xero-callback
# XERO_CLIENT_SECRET is only for Web apps
```

Scopes requested: `offline_access accounting.invoices accounting.contacts`.

## Connect

Start the API, set `XERO_API_KEY` to a valid API key, then run:

```bash
python scripts/xero_auth_cli.py
```

Manual alternative (all calls need the `X-API-Key` header):

1. `GET /api/v1/integrations/xero/connect` returns `authorization_url`, `state` and `code_verifier`.
2. Open the URL and approve. The browser lands on a page that fails to load; copy `code` from its address.
3. `POST /api/v1/integrations/xero/callback` with `{"code": "...", "code_verifier": "...", "state": "..."}`.

The `state` expires after 10 minutes and is kept in memory, so restarting the API cancels a login in progress.

## Choose the organisation

| Call | Purpose |
|------|---------|
| `GET /api/v1/integrations/xero/status` | Connected? Which organisation? |
| `GET /api/v1/integrations/xero/tenants` | List authorised organisations |
| `POST /api/v1/integrations/xero/tenants/select` | Switch, with `{"tenant_id": "..."}` |

On first login the first organisation returned by Xero is selected, so check `status`. SAIW pushing is paused (trial ended): use Demo Company with fake invoices only.

## When an invoice is pushed

All of these must be true:

- `XERO_ENABLED=true` and a client ID is set
- invoice status is `done`
- `invoice.organization_id` matches a stored credential (the default login is stored under the all-zero UUID; uploads currently have no organisation, so they are skipped)

The Xero ID is saved in `invoice.xero_invoice_id`. Access tokens refresh automatically. Tokens are stored **unencrypted** in the `xero_credentials` table.

## Troubleshooting

| Error | Fix |
|-------|-----|
| `invalid_scope` | Check the app is a Desktop app and supports the scopes above |
| `unauthorized_client` | Redirect URI differs between the portal and `.env` |
| `400` from `identity.xero.com/connect/token` | Refresh token expired or revoked: connect again |
| Port 8000 stuck | Run the API on another port and set `XERO_API_URL` |
