# Feature guide

A module-by-module tour of the screens and workflows implemented today.
For a status summary (what's solid vs. what's missing) see
[../memory.md](../memory.md); for the SaaS rollout plan see
[saas_roadmap.md](saas_roadmap.md). This document focuses on **how to use**
what exists, not on its completeness.

## Authentication & dashboard

- **Self-service sign-up (`/signup/`)** — Public form that atomically creates
  a minimal organization (`Tenant`) and an `ADMIN` user (`is_staff=False`) and
  signs you right in, with no `/admin/` setup required.
- **Sign in (`/login/`)** — Accepts either email (case-insensitive) or legacy
  username via `EmailOrUsernameBackend`.
- **Password reset (`/password-reset/`)** — Complete reset flow with
  non-enumerating requests and single-use tokens. Emails print to the console
  locally when `EMAIL_HOST` is blank and switch to SMTP via environment
  variables.
- **Dashboard (`/`)** —
  - Domain-grouped, collapsible left-hand sidebar (`Overview`, `Inventory`,
    `Sales`, `Purchases`, `Reports`, `Settings`) persisted in `localStorage`
    and collapsing to icon-only mode to give wide tables full screen width.
  - Top bar with live product search (`/inventory/products/?q=...`), user
    initials avatar, and admin settings shortcut.
  - Financial insights row (visible to `can_manage_payments` / superusers)
    with a shared period selector and synced CSV export:
    - **Sales vs Purchases** card: tax-exclusive Net Sales, Net Purchases,
      their difference (`% of net sales`), and a Chart.js bar chart.
    - **Total Expenses** card: billed purchases less debit notes broken down
      by goods, net input GST, and freight/adjustments, plus a separate
      **Cash disbursed** box (supplier payments + customer refunds).
  - Live stock-health KPI cards (Expired, Critical Expiry, Short Expiry, Low
    Stock) and an expiring-batches table below.

| Sign in | Sign up | Dashboard |
| --- | --- | --- |
| ![Sign in](screenshots/login.png) | ![Sign up](screenshots/signup.png) | ![Dashboard](screenshots/dashboard.png) |

## Setup (masters)

| Screen | URL | Notes |
| --- | --- | --- |
| Manufacturers | `/catalog/manufacturers/` | Short code printed on bills (e.g. `CIPLA`); admin-only create/edit |
| Medicines & Products | `/inventory/products/` (list), `/catalog/products/new/`, `/catalog/products/<id>/edit/` | Unified catalog + stock view with optional `short_code` (uppercased, unique per tenant when non-empty), flat **Standard** items (`unit_label`, `pack_display`), **Composite** items (`ProductComponent` recipes), GST rate override, and `min_stock_level` |
| Tax Codes (HSN) | `/catalog/hsn/` | HSN code + default GST rate |
| Customers | `/parties/?type=customer` | Filtered list with pending bill counts, overdue alerts, and links to **Customer Overview** (`/parties/<id>/`) |
| Suppliers | `/parties/?type=supplier` | Filtered supplier list backed by the unified `Party` master (dual-role parties appear in both lists) |
| Organization Profile | `/agency/` | Tenant (agency) legal identity, GSTIN, DL numbers, invoice numbering prefixes, expiry thresholds, bank details, footer, logo |

All master lists are tenant-scoped and searchable; writes are admin-only.

![Stock and products](screenshots/products.png)
![Customers](screenshots/parties.png)

## Customer overview

- **Customer Overview (`/parties/<id>/`)** — Per-customer hub displaying:
  - Total billed, collected, pending, overdue amount/count, and live ledger
    balance (`% of credit limit`).
  - **Pending Payments** table (unpaid and partially paid credit bills, oldest
    first) with overdue badges and direct **Record Payment** buttons.
  - **All Invoices** history filterable by `All`, `Due`, `Partially Paid`,
    `Paid`, and `Returned` with quick `Pay` / `View` / `Print` actions.

![Customer overview](screenshots/customer_overview.png)

## Stock

- **Stock & Batches (`/inventory/products/`)** — Unified inventory and product
  overview searchable by name, SKU/short code, or batch number, with item-type,
  stock-level, and batch-status filters. Displays `Total Stock Value`,
  low-stock/critical/expired summary cards, `Base` / `Composite` badges,
  expandable component breakdowns, unit ratios, and direct actions (`Edit`,
  `Adjust`, `Batches`, `Components`).
- **Product Batch Details (`/inventory/products/<id>/`)** — FEFO-ordered list
  of batches for a standard item, filterable by `All` / `Expired` / `Critical`
  / `Short expiry`, showing MRP, purchase rate, sale rate, stock, status,
  sale-rate edits, and expiry-return links.
- **Opening Stock (`/inventory/opening/`)** — Audited entry for starting
  balances on standard items (composite items are rejected). Quantities and
  rates are entered directly in the product's stocked unit. Submissions use
  immutable movement references as idempotency keys so replaying the form
  cannot double the quantity. Conflicting expiry/rate updates on an existing
  batch are rejected.
- **Quarantine (`/inventory/quarantine/`)** — Returned stock held separately
  from sellable inventory, with release controls.

![Product batch details](screenshots/inventory.png)

## Purchasing

- **Record Purchase (`/purchase/new/`)** — Compact, horizontally scrollable
  line-by-line spreadsheet entry UI:
  - Header: supplier, bill date, supplier invoice no/date, invoice type,
    payment mode, tax-inclusive toggle, freight, and adjustment (no extra GST
    is applied to freight/adjustments).
  - Lines: short-code quick-pick (`Code` + `Enter` jumps straight to `Batch No`),
    floating searchable product dropdown, batch number, exact expiry date,
    MRP, rate, sale rate, quantity, free quantity, optional discount (defaults
    to `0`), and optional GST override (placeholder shows the product default).
  - **Unpack-on-receipt:** purchasing a single-component composite (e.g.,
    `1 × Box` where `Box → 10 × Strip`) automatically unpacks `10` onto the
    component `Strip` batch and divides MRP/sale rate accordingly.
    Multi-component kits cannot be purchased directly.
  - Keyboard shortcuts: `Code` + `Enter` quick pick, `F2` product search,
    `Alt+N` add row, `Enter` next/new row, `Alt+S` finalize.
- **Purchase Bills (`/purchase/`)** — List/detail of finalized purchases.
  Purchase cancellation is not implemented.
- **Purchase Debit Notes (`/purchase/returns/`)** — Partial purchase returns,
  including expiry returns without an original purchase reference (the operator
  supplies supplier, agreed tax-exclusive credit rate, and GST — these require
  accountant review).

![Purchase entry](screenshots/purchase_new.png)

## Sales billing

- **New Sales Bill (`/billing/new/`)** — Redesigned primary billing workflow:
  - Top 4-column metadata card: searchable **Customer** combobox, locked
    read-only **Bill No** preview (does not reserve or increment sequence
    numbers on load), **Bill Date**, and **Payment Mode**.
  - **Bill Items** table with `Base` / `Composite` pill badges, automatic FEFO
    batch preselection (with available stock hint or `FEFO kit` badge for
    multi-component kits), `Qty`, `Free`, `Rate (₹)` (tax-exclusive, defaulted
    from batch sale rate), `Disc %`, live `GST %`, and live line `Amount (₹)`
    (GST-inclusive on Tax Invoices).
  - **Stock Impact & Notes**: live **Auto-deduction** callout showing exact
    standard items, composite packs, and total underlying units to be deducted
    (switches to an amber warning when a batch is missing), invoice notes, and a
    collapsible **Invoice Options** panel (`invoice_type`, `bill_discount_pct`,
    `freight`, `adjustment`).
  - **Bill Summary**: `Subtotal`, `Discount`, `CGST`/`SGST` or `IGST`,
    `Freight`/`Adjustment`/`Round-off`, **Grand Total**, projected customer
    balance, and non-blocking credit-limit warning. Uses a local estimate until
    a customer and complete lines exist, then switches to the server preview.
  - Clicking **Generate & Print Bill** redirects to the invoice detail page
    with a confirmation banner containing direct **Print Bill** and
    **Download PDF** actions.
  - Keyboard shortcuts: `Code` + `Enter` quick pick (auto-selects FEFO batch
    and jumps to `Qty`), `F2` product search, `Alt+N` add row, `Enter`
    next/new row, `Alt+S` finalize.
  - Atomic stock locking and submission keys prevent overselling and duplicate
    submissions.

![New sales bill](screenshots/billing_new.png)

- **Sales Bills (`/billing/`)** — List/detail views with derived payment
  statuses (`Paid`, `Partially Paid`, `Due`, `Overdue`), print (`/print/`) and
  A5 WeasyPrint PDF (`/pdf/`) views.
- **Record Payment (`/billing/<id>/pay/`)** — Direct payment recording against
  a finalized credit sales invoice, creating an allocated receipt voucher.
- **Credit Notes (`/billing/returns/`)** — Partial sales returns restoring
  stock (or moving it to quarantine) via `SalesItemConsumption`, with print/PDF
  views and ledger reversals.

## Finance (ledger)

- **Payments & Receipts (`/ledger/vouchers/`)** — Record customer receipts,
  supplier payments, and customer refunds, with optional allocation to specific
  credit sales/purchases.
- **Receivables & Payables (`/ledger/outstanding/`)** — Party balances and
  basic ageing. Voucher/allocation cancellation is not implemented.

## Reports & exports (`/reports/`)

> Working summaries only — **not** official GST filing formats. Reconcile
> with a qualified accountant before relying on any of these for filing.

| Profit & Loss | Reports & exports |
| --- | --- |
| ![Profit and Loss](screenshots/pnl.png) | ![Reports & exports](screenshots/reports.png) |

| Report | Format | Notes |
| --- | --- | --- |
| Profit & Loss | View + CSV + JSON | Taxable sales and purchases net of returns with Chart.js bar/line toggle, saved browser filters, and presets (`3`/`6`/`12` months to date, current Indian FY to date, and its four quarters) plus custom inclusive ranges up to 24 calendar months. JSON also returns `expenses` and `difference_pct`. Not accounting profit: historical COGS, inventory changes, and operating expenses are excluded. |
| Stock Valuation | CSV | Includes expired and quarantined stock; valued directly in each standard product's stocked unit (`mrp × current_qty`). |
| Sales Register | CSV (by month) | Excludes credit notes — export the credit note register separately |
| Sales Tax Summary (HSN) | CSV (by month) | HSN-wise GST summary |
| Purchase Register | CSV (by month) | Excludes debit notes — export the debit note register separately |
| B2B / B2C Sales Summary | CSV (by month) | Split by registered vs. unregistered customers |
| Sales Credit Notes / Purchase Debit Notes | CSV (by month) | Separate registers for returns |

## API

JWT-authenticated REST endpoints for products (including `short_code`,
`is_composite`, `unit_label`, `components`), batches, parties, sales,
purchases, returns, and vouchers — all tenant-scoped. See [api.md](api.md) for
details and `/api/docs/` for interactive documentation.

## PWA / offline

The app is installable as a PWA. Offline mode currently shows a generic
"you're offline" fallback page only — no business data or transactions are
cached for offline use yet. Authenticated, login/signup/password-reset, and JWT
responses are sent with `private, no-store` so sensitive data isn't cached by
the browser.
