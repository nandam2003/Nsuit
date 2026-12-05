# Architecture

This document describes how NMed is put together: the multi-tenant data
model, the Django app layout, the request lifecycle, and the safety nets
that protect finalized financial documents. For a list of implemented
screens and workflows, see [features.md](features.md). For current
implementation status and known gaps, see [../memory.md](../memory.md).

## Project layout

```
D:\NSuit
├── nsuite/                  # Django project root (manage.py lives here)
│   ├── config/              # Settings, URLconf, DRF/API wiring, ASGI/WSGI
│   │   └── settings/        # base.py, local.py, ci.py, test.py, production.py
│   ├── nsuite_core/         # Platform layer: tenant model base, custom User,
│   │   │                    # tenant context, auth, dashboard, PWA, JWT API
│   ├── nmed/                # Business apps (see below)
│   ├── templates/           # Shared/base templates
│   ├── static/               # CSS/JS assets
│   └── media/                # Uploaded logos, generated invoice PDFs (gitignored)
├── requirements/             # base.txt / local.txt / production.txt
├── docs/                     # This documentation + screenshots
├── memory.md                 # Implementation handoff notes (status & risks)
└── .env.example               # Template for .env.local (never commit real secrets)
```

### `nmed` business apps

| App | Responsibility |
| --- | --- |
| `nmed.tenants` | `Tenant` (agency) profile, invoice numbering sequences |
| `nmed.parties` | Unified `Party` model for customers, suppliers, and doctors |
| `nmed.catalog` | `Manufacturer`, `HsnCode`, `Product` masters and unit conversion |
| `nmed.inventory` | `Batch` stock records, opening stock, expiry alerts |
| `nmed.purchasing` | Purchase entry, supplier ledger postings, purchase returns |
| `nmed.billing` | Sales entry/posting, PDF invoices, sales returns, REST API |
| `nmed.ledger` | Vouchers (receipts/payments/refunds), allocations, ageing |
| `nmed.reports` | CSV working reports and the profit & loss view |
| `nmed.jobs` | Scheduled background jobs (e.g. expiry scan) run via `django-q2` |

## Multi-tenancy model

NMed is a single Django project serving multiple medical agencies
("tenants"). Isolation is enforced at the ORM layer rather than with
separate databases or schemas:

- `nsuite_core.models.Tenant`-less base class `TenantModel` (abstract) gives
  every business model a UUID primary key, a `tenant` foreign key, and
  `created_at`/`updated_at` timestamps.
- `TenantModel.objects` is a `TenantManager` that **always** filters by the
  tenant stored in the current request's context, and **raises** if no
  tenant context has been set — this fails closed instead of silently
  leaking data across tenants.
- `TenantModel.unscoped_objects` is a plain `Manager` for intentional
  cross-tenant work (Django admin, background jobs); it must be used
  deliberately and sparingly.
- `nsuite_core.context` stores the active tenant id in a
  `contextvars.ContextVar`, and `TenantContextMiddleware`
  (`nsuite_core/middleware.py`) sets it from `request.user.tenant_id` at the
  start of every request and clears it in a `finally` block, so a failed
  view can never leak tenant context into the next request.

This means: any new model that stores tenant-scoped data **must** inherit
`TenantModel`, and any new workflow that touches multiple records (forms,
services) must independently verify that linked objects (e.g. a selected
batch or customer) belong to the same tenant — the manager scoping is not a
substitute for that check on writes.

## Request lifecycle

1. `AuthenticationMiddleware` resolves `request.user` from the session (or,
   for `/api/`, from a JWT via `TenantJWTAuthentication`).
2. `TenantContextMiddleware` sets the tenant context for the duration of the
   request and guarantees it's cleared afterwards.
3. `HtmxMiddleware` tags `request.htmx` so views/templates can return partial
   fragments for HTMX-driven interactions (search boxes, dynamic line items).
4. Views enforce **role-based authorization** before touching data (see
   `RoleRequiredMixin`), then call into app-level `services.py` modules that
   perform the actual business logic inside atomic transactions.
5. Authenticated and JWT-token responses are marked `private, no-store` so
   browsers and intermediaries never cache tenant data.

## Document finality & guard rails

Financial documents (sales/purchase invoices, returns, vouchers) are
finalized atomically and are not meant to be edited afterwards:

- Posting services wrap stock changes, ledger entries, and
  invoice-number allocation in a single transaction, using
  `select_for_update()` on the invoice sequence to avoid duplicate numbers
  under concurrent requests.
- Database-level guards (PostgreSQL and SQLite triggers) reject
  edits/deletes of finalized documents, items, stock movements, vouchers,
  allocations, and ledger financial fields, as a defense-in-depth layer
  below the application/service code. Ledger entries still permit
  running-balance recalculation.
- **Important for future migrations:** SQLite's table-rebuilding migration
  strategy can silently drop these triggers. Any migration that touches a
  guarded table must explicitly reinstall the guard and be tested on both
  PostgreSQL and SQLite.
- Idempotency keys (e.g. on opening-stock movements) prevent a replayed
  form submission from double-posting a transaction.

## Background jobs

`django-q2` runs scheduled and queued work (e.g. the daily expiry scan via
`python manage.py schedule_expiry_scan`) using PostgreSQL as the broker.
Dashboard expiry/stock counts are computed live on each request and do
**not** depend on the worker running — the worker is only required for the
scheduled scan itself. Run `python manage.py qcluster` to process the queue.

## Settings profiles

| Settings module | Used for |
| --- | --- |
| `config.settings.local` | Local development (PostgreSQL, debug toolbar) |
| `config.settings.test` | In-memory SQLite, fast unit tests (`manage.py test`) |
| `config.settings.ci` | PostgreSQL + concurrency tests (`pytest`), used in GitHub Actions |
| `config.settings.production` | Production (S3/Sentry optional via env vars) |

Configuration is loaded from `.env.local` (preferred) or `.env` via
`python-decouple`; see [.env.example](../.env.example) for the full list of
variables (database, `SECRET_KEY`, optional AWS S3 and Sentry settings).
