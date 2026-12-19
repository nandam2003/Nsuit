# Architecture

This document describes how NMed is put together: the multi-tenant data
model, the Django app layout, the request lifecycle, and the safety nets
that protect finalized financial documents. For a list of implemented
screens and workflows, see [features.md](features.md). For the phased SaaS
plan, see [saas_roadmap.md](saas_roadmap.md). For current implementation
status and known gaps, see [../memory.md](../memory.md).

## Project layout

```
D:\NSuit
├── nsuite/                  # Django project root (manage.py lives here)
│   ├── config/              # Settings, URLconf, DRF/API wiring, ASGI/WSGI
│   │   └── settings/        # base.py, local.py, ci.py, test.py, production.py
│   ├── nsuite_core/         # Platform layer: tenant model base, custom User,
│   │   │                    # email/username auth backend, signup/reset,
│   │   │                    # tenant context, dashboard, PWA, JWT API,
│   │   │                    # management commands (e.g. clean_dev_db)
│   ├── nmed/                # Business apps (see below)
│   ├── templates/           # Shared/base, auth, dashboard & app templates
│   ├── static/              # CSS/JS assets
│   └── media/               # Uploaded logos, generated invoice PDFs (gitignored)
├── requirements/            # base.txt / local.txt / production.txt
├── docs/                    # This documentation + screenshots
├── memory.md                # Implementation handoff notes (status & risks)
└── .env.example             # Template for .env.local (never commit real secrets)
```

### `nmed` business apps

| App | Responsibility |
| --- | --- |
| `nmed.tenants` | `Tenant` (organization/agency) profile, invoice numbering sequences |
| `nmed.parties` | Unified `Party` model for customers, suppliers, and doctors; split customer/supplier lists & `CustomerOverviewView` |
| `nmed.catalog` | `Manufacturer`, `HsnCode`, `Product` (short codes, standard & composite flags), `ProductComponent` recipes |
| `nmed.inventory` | `Batch` stock records (flat stocked unit), opening stock, quarantine tracking, expiry alerts, unified `/inventory/products/` view |
| `nmed.purchasing` | Line-by-line purchase entry, unpack-on-receipt for single-component composites, supplier ledger postings, purchase returns |
| `nmed.billing` | Sales entry/posting, `SalesItemConsumption` tracking, derived invoice payment status (`payment_status.py`), direct invoice payments, PDF invoices, sales returns |
| `nmed.ledger` | Vouchers (receipts/payments/refunds), sales & purchase allocations, party balances, ageing |
| `nmed.reports` | CSV working reports, `pnl_service.py` (sales vs. purchases + expense/cash-outflow summaries), interactive Profit & Loss view/CSV/JSON |
| `nmed.jobs` | Scheduled background jobs (e.g. expiry scan) run via `django-q2` |

## Multi-tenancy & authentication model

NMed is a single Django project serving multiple medical agencies
("tenants"). Isolation is enforced at the ORM layer rather than with
separate databases or schemas:

- `TenantModel` (`nsuite_core/models.py`, abstract) gives every business model
  a UUID primary key, a `tenant` foreign key, and `created_at`/`updated_at`
  timestamps.
- `TenantModel.objects` is a `TenantManager` that **always** filters by the
  tenant stored in the current request's context, and **raises** if no
  tenant context has been set — failing closed instead of leaking data across
  tenants.
- `TenantModel.unscoped_objects` is a plain `Manager` for intentional
  cross-tenant work (Django admin, background jobs); it must be used
  deliberately and sparingly.
- `nsuite_core.context` stores the active tenant id in a
  `contextvars.ContextVar`, and `TenantContextMiddleware`
  (`nsuite_core/middleware.py`) sets it from `request.user.tenant_id` at the
  start of every request and clears it in a `finally` block so a failed view
  can never leak tenant context into the next request.
- `User.email` is normalized on save with a case-insensitive conditional unique
  constraint (`unique_user_email_ci`, allowing blank legacy/test emails).
  `EmailOrUsernameBackend` (`nsuite_core/auth_backends.py`) authenticates by
  email first, then username. Public `/signup/` atomically creates a minimal
  `Tenant` and an `ADMIN` user with `is_staff=False`.

Any new model that stores tenant-scoped data **must** inherit `TenantModel`,
and any new workflow touching multiple records (forms, services) must
independently verify that linked objects belong to the same tenant — manager
scoping is not a substitute for explicit write-side checks.

## Standard & composite inventory model

Instead of a fixed 3-level Box/Strip/Unit conversion hierarchy, NMed stocks
every physical SKU as a flat **Standard item** (`is_composite=False`) with an
optional descriptive `unit_label` (e.g. `Strip`, `Tablet`, `Bottle`).
`Batch.current_qty`, `purchase_rate`, `sale_rate`, and `mrp` are all stored
directly in that stocked unit.

**Composite items** (`is_composite=True`) link to one or more standard items
via `ProductComponent` (same tenant, no self-reference, no nested composites):

- **Single-component composite (e.g. `Box → 10 × Strip`):** Purchasing
  unpacks received quantity onto the component's batch (dividing MRP and sale
  rate by the factor); selling deducts `qty × factor` from the chosen
  component batch.
- **Multi-component kit:** Cannot be purchased directly; selling deducts
  across component batches in FEFO order and records exact batch deductions in
  `SalesItemConsumption` so sales returns can restore or quarantine stock
  accurately.

## Request lifecycle

1. `AuthenticationMiddleware` resolves `request.user` from the session (or,
   for `/api/`, from a JWT via `TenantJWTAuthentication`).
2. `TenantContextMiddleware` sets the tenant context for the duration of the
   request and guarantees it's cleared afterwards.
3. `HtmxMiddleware` tags `request.htmx` so views/templates can return partial
   fragments for HTMX-driven interactions.
4. Views enforce **role-based authorization** before touching data (see
   `RoleRequiredMixin`), then call into app-level `services.py` modules that
   perform business logic inside atomic transactions.
5. Authenticated, auth pages (`/login/`, `/signup/`, `/password-reset/*`),
   and JWT-token responses are marked `private, no-store` so browsers and
   intermediaries never cache sensitive or tenant data.

## Document finality & guard rails

Financial documents (sales/purchase invoices, returns, vouchers) are
finalized atomically and are immutable afterwards:

- Posting services lock `tenant`, `party`, `product`, and `batch` in a
  consistent order, wrapping stock changes, ledger entries, and
  invoice-number allocation in a single transaction with `select_for_update()`
  on the invoice sequence to prevent duplicate numbers under concurrency.
- Payment status on finalized sales invoices (`Paid`, `Partially Paid`, `Due`,
  `Overdue`) is **derived** dynamically from `PaymentAllocation` and finalized
  `SalesReturn` records rather than mutating the invoice row.
- Database-level guards (PostgreSQL and SQLite triggers) reject
  edits/deletes of finalized documents, items, stock movements, vouchers,
  allocations, and ledger financial fields as defense-in-depth below the
  service layer. Ledger entries still permit running-balance recalculation.
- **Important for future migrations:** SQLite's table-rebuilding migration
  strategy can silently drop these triggers. Any migration that touches a
  guarded table must explicitly reinstall the guard and be tested on both
  PostgreSQL and SQLite.
- Idempotency keys (e.g. on sales, opening-stock movements, and vouchers)
  prevent replayed form submissions from double-posting transactions.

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
| `config.settings.production` | Production (S3/SMTP/Sentry optional via env vars) |

Configuration is loaded from `.env.local` (preferred) or `.env` via
`python-decouple`; see [.env.example](../.env.example) for the full list of
variables (database, `SECRET_KEY`, optional email/SMTP, AWS S3, and Sentry).
