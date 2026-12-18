# Feature guide

A module-by-module tour of the screens and workflows implemented today.
For a status summary (what's solid vs. what's missing) see
[../memory.md](../memory.md); this document focuses on **how to use** what
exists, not on its completeness.

## Authentication & dashboard

- Sign in at `/login/` with a Django user account. Only users with a role
  can act on tenant-scoped screens — a new user has no agency until a
  superuser assigns one via `/admin/`.
- The dashboard (`/`) shows quick actions (new sales bill, new purchase
  entry), expiry/low-stock alert cards, a navigation hub to every module
  grouped by Setup / Stock / Transactions / Finance, and a 6-month
  profit & loss summary.

![Dashboard](screenshots/dashboard.png)

## Setup (masters)

| Screen | URL | Notes |
| --- | --- | --- |
| Manufacturers | `/catalog/manufacturers/` | Short code printed on bills (e.g. `CIPLA`); admin-only create/edit |
| Medicines & Products | `/catalog/products/` | 3-level packaging hierarchy (Box → Strip → Tablet/ml), GST rate overrides HSN, min stock threshold for low-stock alerts |
| Tax Codes (HSN) | `/catalog/hsn/` | HSN code + default GST rate |
| Customers & Suppliers | `/parties/?type=customer`, `/parties/?type=supplier` | Separate filtered lists backed by a single `Party` master with GSTIN/DL/PAN/Aadhaar fields, credit limit & period. Both-type parties appear in both lists; `/parties/` defaults to customers. |
| Organization Profile | `/agency/` | Tenant (agency) legal identity, GSTIN, invoice numbering prefixes, bank details, invoice footer, logo |

All master lists are tenant-scoped and searchable; writes are admin-only.

![Products](screenshots/products.png)
![Customers & suppliers](screenshots/parties.png)

## Stock

- **Stock & Batches** (`/inventory/`) — searchable list of all batches,
  filterable by All / Expired / Critical / Short expiry, showing product,
  batch, expiry, MRP, remaining stock, and status.
  Billing users can correct a batch's tax-exclusive sale rate per selected
  unit; future sales use the updated rate.
- **Opening Stock** (`/inventory/opening/`) — audited entry for starting
  balances. Search or browse products, then select a full expiry date using
  the calendar.
  Submissions use immutable movement references as idempotency
  keys so replaying the form cannot double the quantity. Existing batches
  with conflicting expiry/rate are rejected rather than silently
  overwritten.

![Stock & batches](screenshots/inventory.png)

## Purchasing

- **Record Purchase** (`/purchase/new/`) — multi-line supplier bill entry:
  searchable product selection, a batch number, and the exact expiry date for each item,
  tax-inclusive or -exclusive rates, free units, per-line discounts
  (optional, default to zero), freight and adjustments (added to totals and
  the supplier ledger, with no additional GST applied to them), and GST
  that defaults from the product but can be overridden per line.
  MRP and sale rate are entered per selected unit; MRP must convert exactly
  to two decimal places per middle pack, and sale rate is stored per base
  unit rounded to four decimal places.
- **Purchase Bills** (`/purchase/`) — list/detail of finalized purchases.
  Purchase cancellation is not implemented.
- **Purchase Debit Notes** (`/purchase/returns/`) — partial purchase
  returns, including expiry returns that have no original purchase
  reference (the operator supplies the supplier, agreed tax-exclusive
  credit rate, and GST — these require accountant review). Returned stock
  can be quarantined and released separately.

## Sales billing

- **Create Sales Bill** (`/billing/new/`) — the primary operator workflow:
  - Customer search/selection, bill date, invoice type (Tax Invoice / Bill
    of Supply), payment mode (Credit / Cash / UPI), bill-level discount,
    freight, and adjustment.
  - Line items: searchable product selection and that product's available
    batches (FEFO-ordered — earliest expiry first), unit (Box/Strip/Unit),
    quantity and free quantity, tax-exclusive
    rate (defaulted from the batch's per-unit sale rate, operator can
    override), and line discount.
    Selecting a batch shows its available stock in base units as of when
    the form loaded; finalizing rechecks current stock.
  - A **live, read-only estimate** recalculates totals as you type, using
    the same Decimal tax/rounding logic as final posting; it warns if a
    credit sale would exceed the customer's credit limit (non-blocking).
  - Keyboard shortcuts: `F2` product search, `Enter` next field, `Alt+S`
    finalize.
  - Finalizing deducts stock (atomically, with locking to prevent
    overselling under concurrent requests), posts the customer ledger, and
    assigns the next invoice number for the tenant/financial year.
  - A submission key prevents a duplicated/replayed form from creating two
    invoices.

![Create sales bill](screenshots/billing_new.png)

- **Sales Bills** (`/billing/`) — list/detail, with print (`/print/`) and
  PDF (`/pdf/`) views rendering an A5 invoice via WeasyPrint.
- **Credit Notes** (`/billing/returns/`) — partial sales returns with their
  own print/PDF views; posts stock and ledger reversals.

## Finance (ledger)

- **Payments & Receipts** (`/ledger/vouchers/`) — record customer
  receipts, supplier payments, and customer refunds, with optional
  allocation to specific credit sales/purchases.
- **Receivables & Payables** (`/ledger/outstanding/`) — party balances and
  basic ageing. Voucher/allocation cancellation is not implemented.

## Reports & exports (`/reports/`)

> Working summaries only — **not** official GST filing formats. Reconcile
> with a qualified accountant before relying on any of these for filing.

![Reports & exports](screenshots/reports.png)

| Report | Format | Notes |
| --- | --- | --- |
| Profit & Loss | View + CSV + JSON | Taxable sales and purchases net of returns, with saved report filters and dashboard presets for rolling months, financial year to date and its four quarters. Custom report dates are inclusive. Their difference is not profit: historical cost of goods sold, inventory changes and expenses are not included. |
| Stock Valuation | CSV | Includes expired and quarantined stock; MRP assumes the middle pack |
| Sales Register | CSV (by month) | Excludes credit notes — export the credit note register separately |
| Sales Tax Summary (HSN) | CSV (by month) | HSN-wise GST summary |
| Purchase Register | CSV (by month) | Excludes debit notes — export the debit note register separately |
| B2B / B2C Sales Summary | CSV (by month) | Split by registered vs. unregistered customers |
| Sales Credit Notes / Purchase Debit Notes | CSV (by month) | Separate registers for returns |

## API

JWT-authenticated REST endpoints for products, batches, parties, sales,
purchases, returns, and vouchers, all tenant-scoped. See
[api.md](api.md) for details and `/api/docs/` for interactive, browsable
documentation.

## PWA / offline

The app is installable as a PWA. Offline mode currently shows a generic
"you're offline" fallback page only — no business data or transactions are
cached for offline use yet. Authenticated and JWT responses are sent with
`no-store` so sensitive data isn't cached by the browser.
