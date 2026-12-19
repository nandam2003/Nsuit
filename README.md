# NMed — Medical Distribution & Billing ERP

NMed is a multi-tenant ERP for pharmaceutical and medical distribution agencies,
built with **Django + HTMX + Alpine.js + Tailwind CSS**. It covers the core
workflow of a medical distribution business: self-service organization sign-up,
master data, a flat standard & composite inventory model (batch/expiry
tracking), GST-aware sales billing with invoice payment tracking, returns,
ledger and payments, expiry alerts, financial insights, and working
GST/accounting reports.

> ⚠️ **Status: under active development.** It is **not** ready for real
> billing, inventory, or GST filing. See [memory.md](memory.md) for the
> detailed, up-to-date implementation status, limitations, and next steps, and
> [docs/saas_roadmap.md](docs/saas_roadmap.md) for the phased SaaS rollout.
> Real use requires review by a qualified GST/accounting professional.

## Screenshots

| Sign in (email or username) | Self-service sign-up |
| --- | --- |
| ![Sign in](docs/screenshots/login.png) | ![Sign up](docs/screenshots/signup.png) |

| Insights dashboard | Stock & batches (products & kits) |
| --- | --- |
| ![Dashboard](docs/screenshots/dashboard.png) | ![Stock and batches](docs/screenshots/products.png) |

| Product batch details (FEFO & expiry) | Customers list |
| --- | --- |
| ![Batch details](docs/screenshots/inventory.png) | ![Customers](docs/screenshots/parties.png) |

| Customer overview & invoice payments | New sales bill (Base & Composite) |
| --- | --- |
| ![Customer overview](docs/screenshots/customer_overview.png) | ![New sales bill](docs/screenshots/billing_new.png) |

| Purchase entry (short-code entry UI) | Profit & Loss report | Reports & exports |
| --- | --- | --- |
| ![Purchase entry](docs/screenshots/purchase_new.png) | ![Profit and Loss](docs/screenshots/pnl.png) | ![Reports](docs/screenshots/reports.png) |

Screenshots were captured at `1440×900` against an isolated synthetic demo
database; no real agency or customer data is shown.

## Key features

- **Self-service auth & SaaS Phase 1** — Public sign-up (`/signup/`) that
  atomically creates a minimal organization (`Tenant`) and `ADMIN` user
  (`is_staff=False`), case-insensitive email-or-username sign-in, and full
  password reset (`/password-reset/`). Emails default to the console backend
  locally and switch to SMTP via environment variables. See
  [docs/saas_roadmap.md](docs/saas_roadmap.md) for planned Phases 2–7
  (onboarding wizard, email verification, team invites, multi-org switching,
  hardening, and subscriptions).
- **Multi-tenant masters & catalog** — Organization profile, manufacturers,
  HSN/GST tax codes, split **Customers** and **Suppliers** lists backed by a
  unified `Party` master (with dual-role parties visible in both lists and a
  dedicated **Customer Overview** screen at `/parties/<id>/`), and
  customizable product **short codes** (trimmed, uppercased, unique per tenant
  when non-empty).
- **Standard & composite inventory model** — Replaces the older 3-level
  Box/Strip/Unit conversion hierarchy with flat **Standard items** (stocked and
  priced directly in their unit, e.g., `Strip`, `Tablet`, `Box`) and
  **Composite items** (`ProductComponent` recipes). Single-component composites
  (e.g., `Box → 10 × Strip`) unpack automatically onto the component batch on
  purchase receipt; multi-component kits deduct across component batches in
  FEFO order during sales.
- **Dashboard insights & collapsible navigation** — Domain-grouped collapsible
  left-hand sidebar (`localStorage` persisted, expanding tables to full width
  in icon-only mode), top-bar product search, **Sales vs Purchases** Chart.js
  widget (tax-exclusive, net of returns), **Total Expenses** widget (billed
  purchases less debit notes broken down by goods/GST/freight, plus a separate
  **Cash disbursed** box so payments are never double-counted), a shared period
  selector with CSV export, live stock-health KPI cards, and an
  expiring-batches table.
- **Inventory & purchasing** — Unified `/inventory/products/` stock overview
  with SKU/name/batch search, `Standard` / `Composite` badges, component
  breakdowns, low-stock/critical/expired alerts, and quarantine tracking.
  Includes FEFO-ordered batch lists, idempotent opening-stock entry, batch
  sale-rate edits, and a compact line-by-line **Purchase Entry** spreadsheet UI
  supporting short-code quick-pick, tax-inclusive/exclusive rates, free units,
  freight/adjustments, weighted-average cost, and supplier ledger postings.
- **Sales billing & invoice payments** — Redesigned **New Sales Bill** UI
  featuring a locked read-only next bill number preview, searchable customer
  combobox, live `Base` / `Composite` pill badges, automatic FEFO batch
  selection, live GST & line amount columns, a dynamic **Stock Impact**
  auto-deduction callout, **Bill Summary** card, **Generate & Print Bill**
  confirmation banner, duplicate-submission protection, and a live read-only
  estimate (with non-blocking credit-limit warnings). Power-user keyboard
  workflow: `Code` + `Enter` quick pick, `F2` product search, `Alt+N` add row,
  `Enter` next/new row, and `Alt+S` finalize. Finalized credit sales display
  derived payment statuses (`Paid`, `Partially Paid`, `Due`, `Overdue`) with a
  direct **Record Payment** workflow (`/billing/<id>/pay/`).
- **Returns & ledger** — Partial sales and purchase returns (credit/debit
  notes), expiry returns without an original purchase reference, quarantine
  stock handling/release, and vouchers for receipts, supplier payments, and
  customer refunds with invoice/purchase allocations, party balances, and basic
  ageing.
- **Expiry & alerts** — Live dashboard counts for expired / critical / short
  expiry batches and low stock, backed by a scheduled `django-q2` scan job.
- **Print & reports** — A5 invoice and return-note PDF rendering with
  WeasyPrint, an interactive **Profit & Loss** report (`/reports/pnl/`) with
  Chart.js bar/line toggle and presets (3, 6, and 12 months to date, current
  Indian financial year to date, its four quarters, and custom ranges up to 24
  calendar months), plus CSV working reports (sales/purchase registers, HSN
  summary, B2B/B2C summaries, credit/debit note registers, and stock
  valuation). These are working summaries, **not** official GST filing formats;
  the Profit & Loss screen compares taxable sales and purchases net of returns
  and does not calculate gross or net accounting profit.
- **API** — JWT-authenticated, tenant-scoped REST endpoints with an OpenAPI
  schema and interactive docs (`/api/schema/`, `/api/docs/`).
- **PWA shell** — Installable, with a generic offline notice (no offline
  business data/transactions yet). Authenticated, auth, and JWT responses send
  `private, no-store` headers.

See [docs/architecture.md](docs/architecture.md) for how these pieces fit
together, and [docs/features.md](docs/features.md) for a per-module
walkthrough.

## Tech stack

- **Backend:** Django 5.2 (Python 3.12+), Django REST Framework,
  SimpleJWT, drf-spectacular, django-q2 for background jobs.
- **Frontend:** Server-rendered Django templates with HTMX, Alpine.js,
  Chart.js, and Tailwind CSS.
- **Database:** PostgreSQL (row-level tenant isolation via `tenant_id` on
  every business model, plus database triggers guarding finalized documents,
  items, stock movements, vouchers, and allocations).
- **PDF rendering:** WeasyPrint (A5 invoices and return notes).
- **Tooling:** Ruff (lint), pytest/pytest-django, GitHub Actions CI.

The root `.gitignore` excludes local credentials, virtual environments,
databases, generated invoices, and collected static files; do not commit real
agency data.

## Setup (Windows)

```powershell
# 1. Activate venv
D:\NSuit\venv\Scripts\Activate.ps1

# 2. Install local dependencies
python -m pip install -r D:\NSuit\requirements\local.txt

# 3. Configure PostgreSQL and environment variables
# Copy .env.example to .env.local only if .env.local does not already exist.
# Set DB_* and SECRET_KEY in .env.local.
# EMAIL_* variables are optional (defaults to console output when EMAIL_HOST is empty).

# 4. Change to the Django project directory
Set-Location D:\NSuit\nsuite

# 5. Run migrations
python manage.py migrate

# 6. Run dev server
python manage.py runserver
```

To create an organization and admin account:

- **Self-service:** Visit `/signup/` to create an organization and `ADMIN`
  account directly (no `/admin/` access needed).
- **Django admin (optional):** Run `python manage.py createsuperuser`, sign in
  at `/admin/`, create a `Tenant`, and assign it with a role to a user.

To reset a local development PostgreSQL database (`DEBUG=True` and local host
required), run `python manage.py clean_dev_db` (add `--recreate-schema` to drop
and recreate the `public` schema and re-run migrations).

For scheduled expiry scans, run `python manage.py schedule_expiry_scan` once
and keep `python manage.py qcluster` running separately. The dashboard itself
calculates live counts without the worker.

On Windows, WeasyPrint requires native Pango/GTK libraries. This installation
has the official WeasyPrint 70.0 runtime in the virtual environment under
`D:\NSuit\venv\Tools\weasyprint\onedir\weasyprint\_internal`. If rebuilding
the environment, install Pango as described in the
[WeasyPrint Windows instructions](https://doc.courtbouillon.org/weasyprint/stable/first_steps.html#windows)
or provide DLL directories via `WEASYPRINT_DLL_DIRECTORIES`.

## Documentation

- [docs/architecture.md](docs/architecture.md) — tenancy model, app layout,
  request lifecycle, and the guard/trigger safety net.
- [docs/features.md](docs/features.md) — a module-by-module tour of screens
  and workflows.
- [docs/api.md](docs/api.md) — using the JWT-authenticated REST API.
- [docs/saas_roadmap.md](docs/saas_roadmap.md) — SaaS Phase 1 implementation
  details and roadmap for Phases 2–7.
- [memory.md](memory.md) — the authoritative, continuously updated
  implementation handoff: verified status, risks, and remaining work.

## Tests

From `D:\NSuit\nsuite`, run:

```powershell
python manage.py test nsuite_core nmed.catalog nmed.parties nmed.tenants nmed.billing nmed.inventory nmed.purchasing nmed.ledger nmed.reports nmed.jobs --settings=config.settings.test
```

These tests use an in-memory SQLite database and do not verify PostgreSQL
locking behavior. For PostgreSQL and concurrency tests, set
`DJANGO_SETTINGS_MODULE=config.settings.ci` and run
`python -m pytest --override-ini addopts= nsuite_core nmed` from the project
directory. This profile creates and removes a uniquely named test database; the
configured database user must have permission to create test databases. GitHub
Actions runs project-wide Ruff and PostgreSQL tests, including PDF rendering.

JWT tokens are available at `/api/token/`; the OpenAPI schema and interactive
documentation are at `/api/schema/` and `/api/docs/`. CSV GST summaries are
working reports, not official filing files. Review calculations and documents
with a qualified accountant before using the application for real transactions.
The web app has an installable PWA shell. Offline mode only shows a reconnect
message; customer data and transactions are not cached for offline use.
