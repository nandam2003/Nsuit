# NMed — Medical Distribution & Billing ERP

NMed is a multi-tenant ERP for pharmaceutical/medical distribution agencies,
built with **Django + HTMX + Alpine.js + Tailwind CSS**. It covers the core
workflow of a medical distribution business: master data, purchasing and
inventory (batch/expiry tracking), GST-aware sales billing, returns, ledger
and payments, expiry alerts, and working GST/accounting reports.

> ⚠️ **Status: under active development.** It is **not** ready for real
> billing, inventory, or GST filing. See [memory.md](memory.md) for the
> detailed, up-to-date implementation status, limitations, and next steps.
> Real use requires review by a qualified GST/accounting professional.

## Screenshots

| Sign in | Dashboard |
| --- | --- |
| ![Sign in](docs/screenshots/login.png) | ![Dashboard](docs/screenshots/dashboard.png) |

| Medicines & products | Customers & suppliers |
| --- | --- |
| ![Products](docs/screenshots/products.png) | ![Parties](docs/screenshots/parties.png) |

| Create sales bill | Stock & batches | Reports & exports |
| --- | --- | --- |
| ![Billing](docs/screenshots/billing_new.png) | ![Inventory](docs/screenshots/inventory.png) | ![Reports](docs/screenshots/reports.png) |

Screenshots were captured against demo data; no real agency or customer data
is shown.

## Key features

- **Multi-tenant masters** — Agency (tenant) profile, manufacturers, HSN/GST
  tax codes, a unified customer/supplier/doctor "Party" master, and products
  with a 3-level packaging hierarchy (Box → Strip → Tablet/ml).
- **Inventory & purchasing** — Product-wise stock totals and batch details,
  including expired and quarantined batches, with expiry tracking;
  opening stock entry, multi-line purchase entry (tax-inclusive/exclusive
  rates, free units, freight/adjustments), weighted-average cost, and
  supplier ledger postings.
- **Sales billing** — FEFO-ordered batch selection, billed/free units, line
  and bill-level discounts, GST computation, stock deduction, customer
  ledger postings, duplicate-submission protection, a live read-only
  estimate, and a keyboard-first UI (`F2` product search, `Alt+S` finalize).
- **Returns & ledger** — Partial sales and purchase returns (credit/debit
  notes), expiry returns without an original purchase reference, quarantine
  stock handling, and vouchers for receipts, supplier payments, and customer
  refunds, with party balances and basic ageing.
- **Expiry & alerts** — Dashboard counts for expired / critical / short
  expiry batches and low stock, backed by a scheduled `django-q2` job.
- **Print & reports** — A5 invoice and return-note PDF rendering with
  WeasyPrint, plus CSV working reports (sales/purchase registers, HSN
  summary, B2B/B2C summaries, credit/debit note registers, stock valuation,
  and a profit & loss report). These are working summaries, **not** official
  GST filing formats. The profit & loss screen compares taxable sales and
  purchases, net of returns, over an inclusive date range of up to 24 calendar
  months. It does not calculate gross or net profit: historical cost of goods
  sold, inventory changes and operating expenses are not included. Presets
  include 3, 6 and 12 months to date, the current Indian financial year to
  date, and its four full quarters. The report remembers its selected period
  in the browser; the dashboard offers the same presets without custom dates.
- **API** — JWT-authenticated, tenant-scoped REST endpoints with an OpenAPI
  schema and interactive docs (`/api/schema/`, `/api/docs/`).
- **PWA shell** — Installable, with a generic offline notice (no offline
  business data/transactions yet).

See [docs/architecture.md](docs/architecture.md) for how these pieces fit
together, and [docs/features.md](docs/features.md) for a per-module
walkthrough.

## Tech stack

- **Backend:** Django 5.2 (Python 3.12+), Django REST Framework,
  drf-spectacular, django-q2 for background jobs.
- **Frontend:** Server-rendered Django templates with HTMX and Alpine.js,
  Tailwind CSS.
- **Database:** PostgreSQL (row-level tenant isolation via a `tenant_id` on
  every business model).
- **PDF rendering:** WeasyPrint (A5 invoices/return notes).
- **Tooling:** Ruff (lint), pytest/pytest-django, GitHub Actions CI.

The root `.gitignore` excludes local credentials, virtual environments, databases,
generated invoices and collected static files; do not commit real agency data.

## Setup (Windows)
```powershell
# 1. Activate venv
D:\NSuit\venv\Scripts\Activate.ps1

# 2. Install local dependencies
python -m pip install -r D:\NSuit\requirements\local.txt

# 3. Configure a PostgreSQL server and database
# Copy .env.example to .env.local only if .env.local does not already exist.
# Set the database connection details and SECRET_KEY in .env.local.

# 4. Change to the Django project directory
Set-Location D:\NSuit\nsuite

# 5. Run migrations
python manage.py migrate

# 6. Create superuser
python manage.py createsuperuser

# 7. Run dev server
python manage.py runserver
```

Migrations were applied to the configured local `nsuite_dev` database. Check the
target and credentials before running `migrate` elsewhere; do not migrate an
existing database without reviewing its history.
A superuser can create an agency in Django admin and assign it to users. Users must
have an agency before using tenant-scoped screens. Agency profile and master data
can then be edited by users with the Admin role.

After creating a superuser, sign in at `/admin/`, create an agency, and assign
that agency and a role to the user. Run `python manage.py schedule_expiry_scan`
once, then keep `python manage.py qcluster` running separately for scheduled
expiry scans. The dashboard itself calculates live counts without the worker.

On Windows, WeasyPrint requires native Pango/GTK libraries. This installation has
the official WeasyPrint 70.0 runtime in the virtual environment under
`D:\NSuit\venv\Tools\weasyprint\onedir\weasyprint\_internal`. If rebuilding the
environment, install Pango as described in the
[WeasyPrint Windows instructions](https://doc.courtbouillon.org/weasyprint/stable/first_steps.html#windows)
or provide DLL directories via `WEASYPRINT_DLL_DIRECTORIES`.

## Documentation

- [docs/architecture.md](docs/architecture.md) — tenancy model, app layout,
  request lifecycle, and the guard/trigger safety net.
- [docs/features.md](docs/features.md) — a module-by-module tour of what
  each screen and workflow does today.
- [docs/api.md](docs/api.md) — using the JWT-authenticated REST API.
- [memory.md](memory.md) — the authoritative, continuously updated
  implementation handoff: verified status, risks, and remaining work.

## Tests
From `D:\NSuit\nsuite`, run:

```powershell
python manage.py test nsuite_core nmed.catalog nmed.parties nmed.tenants nmed.billing nmed.inventory nmed.purchasing nmed.ledger nmed.reports nmed.jobs --settings=config.settings.test
```

These tests use an in-memory SQLite database and do not verify PostgreSQL locking behavior.
For PostgreSQL and concurrency tests, set `DJANGO_SETTINGS_MODULE=config.settings.ci`
and run `python -m pytest --override-ini addopts= nsuite_core nmed` from the
project directory. This profile creates and removes a uniquely named test database;
the configured database user must have permission to create test databases.
GitHub Actions runs project-wide Ruff and PostgreSQL tests, including PDF rendering.

JWT tokens are available at `/api/token/`; the OpenAPI schema and interactive
documentation are at `/api/schema/` and `/api/docs/`. CSV GST summaries are
working reports, not official filing files. Review calculations and documents
with a qualified accountant before using the application for real transactions.
The web app has an installable PWA shell. Offline mode only shows a reconnect
message; customer data and transactions are not cached for offline use.
