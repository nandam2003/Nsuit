# NMed implementation handoff

Last updated: 2026-12-19 (New Sales Bill UI redesign with locked next bill
number preview, Base/Composite pill badges, live GST/amount columns, Stock
Impact auto-deduction callout, Bill Summary card, and print-ready confirmation
banner). This is
a development handoff, not a claim that the application is ready for medical,
inventory, accounting, or GST use.

## References and direction

- `C:\Users\rishi\OneDrive\Desktop\Medical Billing Agency - Technical Implementation Plan.pdf`
  describes the billing workflow, tax math, inventory, reports, and phased roadmap.
- `C:\Users\rishi\OneDrive\Desktop\NSuit_NMed_Stage1.md` gives a more detailed
  NSuit/NMed architecture, questions and phase breakdown. Its questions and
  recommendations are not by themselves evidence of user approval.
- `C:\Users\rishi\OneDrive\Desktop\medical_agency_bill.jpeg` is the sample bill:
  landscape Bill of Supply with agency and customer details, MFR, HSN, product,
  pack, batch, expiry, MRP, qty, free qty, rate, discount, amount and totals.
- Preserve existing work and update this file after each substantive increment.
  Do not include passwords, real customer details, or other sensitive data here.

## Verified implementation status

Assessment is based on the source tree and tests, not on features suggested by
model docstrings. No reliable percentage can be inferred from model count.

| Area | Status |
| --- | --- |
| Project scaffold | Django settings, URL routing, custom user, tenant context, DRF schema configuration, django-q2 configuration and dependencies exist. Startup system checks pass. |
| Database | The user updated PostgreSQL credentials. The missing local `nsuite_dev` database was created and all current migrations were applied, including `nsuite_core.0002_document_guards`. Tests also use isolated SQLite or temporary PostgreSQL databases. |
| Login/dashboard | Login, POST logout, stock alerts and navigation are implemented. The dashboard warns when no agency is assigned. |
| Manufacturer master | Tenant-scoped searchable list and administrator-only create/edit, with duplicate-code validation and inactive status. No pagination, delete or manufacturer detail page yet. |
| Other masters | Tenant profile and searchable party, HSN and product list/create/edit screens exist, with administrator-only writes and tenant-scoped product relations. Tenant creation is restricted to superusers in Django admin; tenant deletion through admin is disabled. Pagination, detail/delete pages, broader validation and a complete onboarding flow remain. |
| Inventory and purchasing | Searchable batches, opening stock and multi-line purchase entry are implemented, including tax-inclusive/exclusive rates, free units, freight/adjustments, weighted-average cost, stock movements and supplier ledger. Purchase cancellation is not implemented. |
| Sales and PDF | Sales entry/posting supports FEFO-ordered batch choices, billed/free units, line/bill discounts, GST, stock deductions, ledger, snapshots and duplicate-submission protection. Client-side customer/batch filtering, projected credit-limit warnings, server-calculated live estimates, F2 product search and Alt+S finalization work. Invoice and return-note A5 PDFs render with WeasyPrint; single/multi-page output and a synthetic sample were checked. Server-side HTMX typeahead and full keyboard-first UX remain. |
| Ledger and returns | Partial sales and purchase returns post notes, stock and ledger entries; returned stock can be held separately in quarantine and released. Vouchers support receipts, supplier payments, customer refunds and optional allocations to credit sales or purchases; party balances and basic ageing exist. Cancellation is not implemented. |
| Expiry and reports | Live dashboard counts, a daily scan job and an idempotent scheduler command exist. The daily schedule is registered, but requires `qcluster` to run. CSV sales, purchase, HSN, B2B/B2C working summaries, separate credit/debit note registers and stock valuation exist; they are not official GST filing formats. |
| API / operations | JWT token/refresh, tenant-scoped product, batch, party, sales, purchase, return and voucher endpoints and OpenAPI schema exist. GitHub Actions runs Ruff and PostgreSQL/PDF tests. An installable PWA shell provides a generic offline notice, not offline business data or transactions. S3 PDF storage, automated backups, field-order workflows and deployment/observability verification remain. |

## Work completed in this continuation

- Corrected invalid Django string model references (`app_label.ModelName`) so
  Django loads the existing models. Declared and installed the previously missing
  `djangorestframework-simplejwt` dependency in the project virtual environment.
- Generated and applied migrations to the newly created local development DB.
- Added isolated SQLite test settings and the login/dashboard templates. Fixed
  the post-login redirect to the existing dashboard.
- Cleared tenant context in middleware even when a view raises. Fixed
  `RoleRequiredMixin` to authorize **before** dispatching the view.
- Added manufacturer list/create/edit with tenant filtering, agency assignment
  on creation, admin-only writes, validation and focused tests.
- Added searchable HSN/product/party masters, agency profile editing,
  superuser-only tenant admin, and focused role and cross-tenant relation tests.
- Added Decimal tax/rounding services used by sales and purchase posting.
- Added searchable inventory, audited opening-stock entry, tenant-specific
  expiry classifications and dashboard alerts. Existing batches with conflicting
  expiry or rates are rejected rather than silently overwritten.
- Added purchase entry, supplier ledger posting, sales posting,
  FEFO-ordered billing, customer/agency snapshots, and print/PDF endpoints.
  Atomic stock and invoice-number locking are exercised on PostgreSQL.
- Added partial customer invoice settlements, vouchers, balances and ageing, and
  submission keys to prevent duplicate sales and vouchers.
- Added customer refunds, partial sales/purchase returns, quarantine releases,
  scheduled expiry snapshots, CSV working reports and JWT API endpoints.
- Added database guards for finalized document/item mutations, stock movements,
  vouchers and allocations; ledger entries permit running-balance recalculation.
- Added PostgreSQL CI with a uniquely named test database and project-wide Ruff;
  safe pre-existing import issues were corrected to make lint enforceable.
- Fixed blank extra invoice rows discovered during a browser end-to-end check.
- Sales billing and purchase receipt start with one required item and support
  removing unsaved rows while retaining at least one. Remaining rows are
  reindexed for preview and submission; sales browser testing confirmed totals,
  stock and ledger entries.
- Purchase and unlinked-expiry-return line discounts are optional and normalize
  blank or omitted values to zero. Purchase GST is also optional and defaults
  from the selected product, while explicit GST remains an override.
- Product creation exposes a selectable base unit. Purchase, sales, opening
  stock, inventory, returns and saved documents display that product-specific
  unit while retaining BOX/STRIP/UNIT internally for stock conversion.
- Added client-side customer/batch filtering and billing keyboard shortcuts;
  verified search, selection reset, dynamic rows and posting in a synthetic browser.
- Added a read-only live invoice estimate using the same Decimal calculation as
  final posting; verified estimate and final amount in the browser and tests.
- Billing now derives a default rate from the batch's per-base-unit sale rate
  and selected unit using exact integer arithmetic; operators may override it.
- Billing previews warn when a credit sale would exceed the customer's limit;
  warnings do not block posting.
- Purchase freight and adjustments are included in totals and supplier ledger;
  no additional GST or cost allocation is applied to those charges.
- Agency/party forms check GSTIN, state code, PAN and Aadhaar formats and
  GSTIN/state/PAN consistency. These checks do not verify government records
  or GSTIN/Aadhaar check digits.
- Product packaging fields cannot be edited after a batch exists, and opening
  balances cannot be edited after ledger posting; PostgreSQL race tests cover
  simultaneous posting and edits.
- Opening-stock submissions now use immutable movement references as
  idempotency keys; replaying a form cannot double the quantity.
- Added supplier payment allocations and purchase ageing, with PostgreSQL
  concurrency tests. Migrations `ledger.0005` and `ledger.0006` were applied
  successfully to the development database.
- Added expiry returns without an original purchase reference, including for
  expired opening stock. The operator must supply the supplier, agreed
  tax-exclusive credit rate and GST; these entries require accountant review.
- Verified a real django-q worker processed an expiry scan against an isolated
  PostgreSQL database; the worker and test database were removed afterward.
- Added an installable PWA shell that caches only a generic offline page, and
  added `no-store` headers to authenticated and JWT token responses. Browser
  testing verified the offline fallback and that no business pages were cached.
- Installed checksum-verified official WeasyPrint 70.0 native libraries inside
  this project's virtual environment. The PDF test renders a real single-page A5
  invoice and verifies page size and extracted text.

## Validation and blockers

- `D:\NSuit\venv\Scripts\python.exe D:\NSuit\nsuite\manage.py check` passed.
- SQLite tests cover isolated migrations and application workflows. SQLite
  skips locking tests and cannot validate PostgreSQL concurrency semantics.
- `makemigrations --check --dry-run --settings=config.settings.test` found no
  model changes. Targeted Ruff checks on the new workflow files passed.
- All 118 tests passed against a uniquely named temporary PostgreSQL database,
  including stock, sales, returns and payment allocation concurrency. The
  temporary test database was removed. A synthetic browser session verified
  login, F2, Alt+S and a complete sale.
- The configured `nsuite_dev` database is reachable and migrated. No agency,
  user or business records were created in it; a superuser must be created by
  the operator. Tests warn that `nsuite\staticfiles` does not exist.
- Local PDF rendering uses native libraries in
  `D:\NSuit\venv\Tools\weasyprint\onedir\weasyprint\_internal`. Rebuilding the
  virtual environment requires reinstalling native Pango/GTK libraries or
  setting `WEASYPRINT_DLL_DIRECTORIES`; see README. A synthetic PDF was visually
  checked against the sample's structure; agency-specific print requirements
  still need user verification.
- Project-wide Ruff passes. The CI-equivalent pytest command passed 118 tests
  against a uniquely named PostgreSQL database; the GitHub-hosted workflow has
  not been run from this non-Git workspace.
- The existing venv reports Python 3.15.0 and Django 5.2.19; production runtime
  compatibility has not been established.

## Important constraints and risks for the next model

- Tenant manager scoping is not a complete isolation boundary: cross-tenant
  foreign keys and writes need explicit validation in forms/services, and
  `unscoped_objects` must be restricted to intentional system work.
- New business workflows must check authorization before mutation, use atomic
  transactions, validate linked objects belong to the same tenant, and test
  cross-tenant rejection. PostgreSQL/SQLite triggers guard final documents,
  items, stock movements, vouchers, allocations and ledger financial fields.
  They do not replace service validation or protect against privileged SQL.
  SQLite table-rebuilding migrations can discard triggers: future migrations
  touching guarded tables must explicitly preserve/reinstall them and test both
  backends. Current guards disallow edits/cancellation of finalized documents;
  a safe cancellation workflow will require a deliberate guard migration.
- `PurchaseItem` has snapshots and a batch FK but no product FK. The current
  purchase workflow creates finalized invoices directly and links batches;
  draft purchase editing would require a deliberate model change.
- `Product` models three packaging units and the purchase model supports
  inclusive or exclusive rates, while the reference documents contain pending
  business decisions. Do not treat model comments as confirmation. Clarify
  decisions that materially affect tax, units, permissions and document format.
- Real billing still requires review by a qualified GST/accounting professional,
  including tax treatment, document requirements, numbering, adjustments,
  returns, snapshots and ledger semantics. Historical documents created before
  snapshot migrations may lack party/agency details; reports flag fallbacks.
- Opening stock locks the product before the batch. Purchase and sales posting
  lock tenant, party, product and batch in that order. Future posting workflows
  must use compatible lock ordering. Opening stock does not post a supplier
  ledger entry.
- Sales bill-level discount is proportionally allocated after line discounts and
  before GST; rounding residuals are allocated by largest remainder. Rates are
  tax-exclusive, and freight and adjustments are added without additional GST.
  Purchase valuation uses a weighted average tax-exclusive taxable cost across
  paid and free base units. Inclusive purchase tax splits may differ by one
  paise between CGST and SGST to preserve the quoted total. These are
  assumptions requiring accounting review.
  The tax helper treats an unregistered buyer as local as stated in the plan;
  this must be reviewed before real interstate sales.
- Invoice ageing subtracts explicit receipt allocations and sales credit notes;
  unallocated receipts affect the party balance but not a specific invoice.
  Supplier ageing similarly uses payment allocations and debit notes. The UI
  allocates at most one document per voucher; the service/API support multiple
  allocations. Return credits cover line amounts only, not original
  invoice freight, adjustments or round-off, and can leave residual balances.
- Separately quarantined customer returns cannot currently be returned directly
  to suppliers. Unlinked expiry return items do not snapshot an HSN in debit-note
  CSV output. Customer refunds are manual vouchers, not automatic payouts.
- Sales and purchase posting format numbers as prefix/FY/sequence (using
  hyphens); the older `InvoiceSequence.next_number` method does not include FY.
  Confirm legal numbering requirements before deployment.

## UI redesign (2026-11-28)

All Django templates were rebuilt with a cohesive design system. No Python/model/URL changes were made.

- **base.html**: Fixed sidebar navigation with section groupings (Masters, Stock, Transactions, Finance, Settings), top header bar with sign-out, CSS design token system (--brand, --accent, --bg, --surface, --border, --radius, etc.), responsive sidebar that collapses to icon-only on narrow screens, alert/message rendering, button/badge/table/form utility classes.
- **login.html**: Centred card with logo, inline error alert.
- **dashboard.html**: 4-KPI stat strip (expired/critical/short/low-stock), quick-action grid grouped by area (Masters, Inventory, Purchasing, Sales, Finance), development disclaimer.
- **master_list.html / master_form.html**: Search bar with clear, table with styled edit buttons, form with error alerts and grouped layout.
- **billing/list.html, detail.html, form.html**: Invoice list with status badges, detail with meta panel + totals card, form with card-based header + item fieldsets + live-estimate preview panel (rich structured layout vs single text line).
- **purchasing/list.html, detail.html, form.html**: Same pattern as billing.
- **inventory/batch_list.html**: Filter chips (All/Expired/Critical/Short), status-coloured badges.
- **ledger/vouchers.html, outstanding.html**: Voucher list with type badge, ageing tables with day-bucket coloured badges.
- **reports/index.html**: Card-per-report grid with inline month pickers and download buttons, warning alert.

All templates passed `manage.py check` (0 issues) after the redesign. No existing JavaScript logic (keyboard shortcuts, preview fetch, unit labels, formset management) was removed — it was preserved and adapted to the new HTML structure (`.item-fieldset` class instead of `fieldset` element).

## Profit & Loss report & dashboard widget (2026-11-29)

- Added `nmed/reports/pnl_service.py` (`pnl_for_range`, `monthly_pnl`, `PnLMonth`) calculating working monthly P&L from finalised documents excluding GST and after discounts:
  - Revenue = `SalesInvoice.taxable_amount` minus `SalesReturnItem.taxable_value`
  - COGS = `PurchaseInvoice.taxable_amount` minus `PurchaseReturnItem.taxable_value`
  - Gross Profit = Revenue - COGS (freight/adjustments excluded from COGS; weighted-average inventory cost is not used here)
- Added `PnlReportView` (`/reports/pnl/`), `PnlJsonView` (`/reports/pnl.json`), and `PnlCsvView` (`/reports/pnl.csv`), all guarded by `AccountantRequiredMixin` and `TenantRequiredMixin`.
- Added `templates/nmed/reports/pnl.html` with YTD summary cards, interactive Chart.js bar/line toggle chart, and 12-month breakdown table.
- Added the Profit & Loss card to `templates/nmed/reports/index.html` with links to the interactive report and CSV export.
- Added the 6-month Profit & Loss chart widget (`#dash-pnl-chart` + 6-month summary cards) to `templates/core/dashboard.html` for users with `can_manage_payments` or `is_superuser`.

## Application naming & navigation (2026-11-29)

- The application brand is now **NMed**; the browser title and login/PWA shell no longer use the “NSuit NMed” label.
- The shared header presents `NMed · Medical ERP`.
- Navigation now uses outcome-oriented section names:
  - Setup: manufacturers, medicines and products, tax codes, and customers/suppliers.
  - Stock: stock and batch inventory.
  - Transactions: purchase bills, purchase debit notes, sales bills, and credit notes.
  - Finance: payments and receipts, receivables and payables, and reports.
  - Settings: organization profile.
- `Party` remains an internal model name for customer/supplier records; customer-facing headings use “Customers & Suppliers” or the context-specific “Customer / Supplier” label.
- `Agency` remains an internal tenant/model concept where compatibility requires it, but visible organization headings and warnings use “Organization”.
- Purchase and sales terminology now distinguishes **Purchase Bills** / **Sales Bills**, with “Record Purchase” and “Create Sales Bill” as clear action labels.

## Dashboard quick-start & single-field customer search (2026-12-03)

- Left-hand sidebar (`templates/core/base.html`): added a **"Quick Actions"**
  nav section, shown right after "Overview" (before "Setup"), with two
  prominently styled (`.nav-item--primary`, solid accent background) links —
  **New Sales Bill** (`sales_create`) and **New Purchase Entry**
  (`purchase_create`) — gated by `user.can_post_invoices or user.is_superuser`,
  matching the permission check already used elsewhere for these actions.
- Dashboard (`templates/core/dashboard.html`): added a `.hero-grid` of two
  large call-to-action cards ("Create Sales Bill" / "Record Purchase") above
  the stock-alert KPI strip, so they are the first thing shown on the
  dashboard. The existing per-area quick-action lists (Setup/Stock/Purchasing/
  Sales/Finance) were left unchanged below.
- Added `.hero-grid`/`.hero-card`, `.nav-item--primary` and `.combo*`/
  `.native-select-hidden` CSS component classes to `base.html` for reuse.
- Fixed the sales bill customer picker (`templates/nmed/billing/form.html`):
  it previously showed **two** redundant controls (a separate search text box
  plus the native `<select>` dropdown, kept in sync via `option.hidden`,
  which did not reliably refresh the visible native dropdown while typing).
  Replaced it with a **single searchable combobox**: the native
  `CustomerChoiceField` select is still rendered (for required-field
  validation and form submission) but visually hidden via
  `.native-select-hidden`; a new `initSearchSelect()` JS helper drives one
  text input + an absolutely-positioned `.combo__menu` list that shows the
  **full customer list when tapped/focused** and narrows it as the user
  types, supports arrow-key/Enter selection and click-outside-to-close, and
  fires a `change` event on the hidden select when an option is chosen so the
  existing live-estimate preview (`schedulePreview()`) still updates. Verified
  interactively in a real browser session (open full list on tap, filter by
  substring, select, re-open shows the full list again rather than just the
  previously selected item).
- The equivalent purchase-entry supplier field (`templates/nmed/purchasing/form.html`)
  still uses a plain native `<select>` with no search at all — not in scope
  for this change, but a candidate for the same `initSearchSelect()` pattern
  if/when supplier search is requested.

## Standard & Composite Item Inventory Model (2026-12-15)

Replaced the forced 3-level unit hierarchy (`BOX`/`STRIP`/`UNIT`, `base_unit_label`,
`units_per_strip`, `strips_per_box`, `middle_pack_label`, `outer_pack_label`,
`catalog/units.py`) with a flat **Standard Item + Composite Item** model across
catalog, inventory, purchasing, billing, returns, reports, REST API, and UI:

- **Catalog (`nmed/catalog/`)**:
  - `Product` now represents the exact unit stocked (`is_composite=False`) with
    an optional descriptive `unit_label` (e.g., `"Strip"`, `"Tablet"`, `"Box"`)
    and `pack_display` for bills. No forced `"Tablet"` default or conversion math.
  - Added `ProductComponent` (`parent` → `component` standard item, `quantity`),
    enforcing same-tenant, no self-reference, and no nested composites-of-composites.
  - Products with existing `Batch`es or used as components cannot be converted to
    composite items.
  - Dedicated catalog templates: `templates/nmed/catalog/product_list.html`
    (shows `Standard` vs `Composite` badges and nested component breakdown
    `↳ N × Component`) and `templates/nmed/catalog/product_form.html` (dynamic
    `ProductComponentFormSet` builder when `is_composite` is checked).
- **Inventory (`nmed/inventory/`)**:
  - `Batch.current_qty`, `purchase_rate`, `sale_rate`, and `mrp` are directly in
    the standard product's stocked unit. Opening stock and batch sale-rate edits
    no longer require unit dropdowns or base-unit conversion; opening stock
    rejects composite items.
  - `QuarantinedStock` now uses `UniqueConstraint(fields=["source_return_item_id", "batch"])`
    to support multi-component kit returns.
- **Purchasing (`nmed/purchasing/`)**:
  - Removed `billing_unit` / `qty_in_base_units`; `PurchaseItem` & `PurchaseReturnItem`
    store `unit_label`, `unpacked_qty`, and `unpacked_free_qty`.
  - **Unpack-on-receipt**: purchasing a single-component composite (e.g.
    `1 × Box` where `Box → 10 × Strip`) automatically unpacks `10` onto the
    component `Strip` batch and divides MRP/sale_rate by `10`. Multi-component
    combos cannot be purchased directly.
  - `templates/nmed/purchasing/form.html` shows an unpack-on-receipt hint when
    a composite item is selected.
- **Billing & Returns (`nmed/billing/`)**:
  - Removed `billing_unit` / `qty_in_base_units`; `SalesItem` tracks `product`,
    nullable `batch`, `unit_label`, `unpacked_qty`, `unpacked_free_qty`, and
    `SalesItemConsumption` records exact batch deductions.
  - Standard items deduct from their selected batch; single-component composites
    filter batches of the component with `current_qty >= component.quantity` and
    deduct `qty × component.quantity`; multi-component kits deduct across
    component batches in FEFO order.
  - `SalesReturn` restores stock (or holds in quarantine) via `SalesItemConsumption`.
  - `templates/nmed/billing/form.html` filters batches for both standard and
    single-component composites, auto-hides the batch picker for multi-component
    FEFO kits, and calculates default pack/kit rates automatically.
- **Reports, API & Migrations**:
  - `StockValuationView` and `HsnSummaryView` updated to direct stocked-unit
    valuation (`mrp * current_qty`).
  - `nsuite_core/api.py` updated (`ProductSerializer` includes `is_composite`,
    `unit_label`, `components`; `SalesLineInputSerializer` & `PurchaseLineInputSerializer`
    drop `unit`).
  - Migrations `catalog.0002`, `inventory.0003`, `purchasing.0005`, `billing.0007`
    generated and applied to `nsuite_dev` (with SQLite trigger reinstallation for
    guarded item tables).
  - Verified: `ruff check .` (0 errors), SQLite test suite (166 passed, 9 skipped),
    and PostgreSQL test suite (174 passed, including all concurrency tests).

## Dashboard insights redesign & sidebar reorganization (2026-12-19)

- **Expenses & P&L insight data (`nmed/reports/pnl_service.py`, `nmed/reports/views.py`, `nsuite_core/views.py`)**:
  - Added `ExpenseSummary` and `expenses_for_range(tenant_id, start, end)` computing
    finalised purchase spend less purchase debit notes: net purchases (goods,
    tax-exclusive), net input GST, freight & adjustments, total billed expenses
    (`PurchaseInvoice.net_amount - PurchaseReturn.net_amount`), and separate
    cash outflow (`PaymentVoucher` `PAYMENT` + `REFUND` sums) so cash payments
    are not double-counted against billed purchases.
  - Extended `PnlJsonView` (`/reports/pnl.json`) with `expenses` and
    `summary.difference_pct` (keeping existing JSON keys intact).
  - Updated `DashboardView` to pass server-rendered 6-month `pnl_summary`,
    `expense_summary`, `insight_period`, `insight_start`, and `insight_end`
    only for users with `can_manage_payments` or `is_superuser`.
- **Reorganized LHS sidebar (`templates/core/base.html`)**:
  - Replaced the flat Quick Actions / Setup / Stock / Transactions / Finance
    groupings with domain-based sections:
    - **Overview**: Dashboard.
    - **Sales**: New Sales Bill (`.nav-item--action`, `can_post_invoices` or superuser), Sales Bills, Credit Notes, Customers.
    - **Purchases**: Purchase Entry (`.nav-item--action`, `can_post_invoices` or superuser), Purchase Bills, Debit Notes, Suppliers, Manufacturers.
    - **Inventory**: Stock & Batches, Medicines & Products, Tax Codes, Opening Stock (`user.is_admin`).
    - **Reports** (`can_manage_payments` or superuser): Reports & Exports, Profit & Loss, Payments & Receipts, Receivables & Payables.
    - **Settings** (`user.is_admin`): Organization Profile.
  - Fixed the `nav_product` → `nav_products` block-name mismatch so product
    list/form pages highlight in the sidebar, and updated `pnl.html` to set
    `nav_pnl` active.
  - Added responsive CSS for `.insights-grid`, `.insight-card`, `.kpi-strip`,
    `.expense-bar`, `.expense-list`, and `.expense-cash`.
- **Redesigned dashboard (`templates/core/dashboard.html`)**:
  - Removed the large top "Create Sales Bill" / "Record Purchase" hero cards and
    the redundant workspace quick-link grid that duplicated sidebar navigation.
  - Added a clean Dashboard header with organization name and inline reporting
    period selector (`#dash-pnl-filter`, shared by both financial widgets) for
    users with `can_manage_payments` or `is_superuser`.
  - Placed a 2-column `.insights-grid` at the top:
    - **Profit & Loss widget**: server-rendered Net Sales, Net Purchases, and
      Sales − Purchases KPI tiles (with `% of net sales`), Chart.js bar chart
      (`#dash-pnl-chart`), link to full report, and tax-exclusive disclaimer.
    - **Total Expenses widget** (`#dash-expenses-card`): headline billed
      purchase spend less debit notes, proportional stacked breakdown bar,
      goods/GST/freight line items, separate Cash Disbursed box (supplier
      payments + customer refunds with voucher links), and a clear footnote
      noting that operating expenses (rent, salaries, utilities) are not yet
      tracked separately.
  - Preserved the 4-card stock-alert KPI strip and expiring-batches table below.
  - Readonly/billing-only users see the clean header ("Stock health and expiry
    overview"), stock KPIs, and expiring-batches table with no financial widgets.
- **Verification**:
  - Added `test_dashboard_insights_expenses_and_sidebar` in `nmed/reports/tests.py`.
  - `ruff check d:\NSuit` passed (0 errors); `manage.py check --settings=config.settings.test` passed (0 issues).
  - SQLite tests passed: `nmed.reports` (14/14 after final assertion update); full targeted run across `nmed.reports`, `nsuite_core`, and `nmed.inventory` passed 55/56 before fixing the test's CSS substring match for `hero-card` (1 skipped).

- **Visual polish pass (2026-12-19)**:
  - Refined design tokens in `base.html`: deeper slate-navy top bar and sidebar
    (`#0d1b30` / `#112138`), cool `#f4f7fb` canvas, crisper `.75rem` card radii
    and soft layered shadows, and soft-slate table headers (`#f8fafc`).
  - Added a working top-bar search box submitting to `product_list?q=...`, user
    initials avatar circle, admin settings gear icon linking to `tenant_profile`,
    and updated medical pulse-cross brand mark.
  - Updated sidebar action buttons (`New Sales Bill`, `Purchase Entry`) to a
    quieter translucent dark-glass style.
  - Refined `dashboard.html` header with pill-styled `Period:` dropdown and
    period-synced `Export Report` button (`pnl_csv`).
  - Styled the 3 P&L KPI tiles with mint (Net Sales), indigo (Net Purchases),
    and emerald/rose (Sales − Purchases with rounded `% of net sales` pill badge)
    tints, and formatted negative values as `-₹...` both server-side and in JS.
  - Updated the Chart.js bar palette to sky blue (`#29a8e0`), warm amber
    (`#fb923c`), and emerald/coral (`#10b981` / `#f87171`), with rounded bars
    and clean legend-free layout.
  - Restyled the Total Expenses bill badge (`.badge-soft-blue`), sky-blue cash
    disbursed box, 4-column stock health cards with `View →` links (including
    Low Stock Items → `inventory_list`), and green `In stock` badge in the
    expiring-batches table.
  - Re-verified: `ruff check d:\NSuit` (0 errors), `manage.py check` (0 issues),
    and SQLite tests across `nmed.reports`, `nsuite_core`, and `nmed.inventory`
    (55 passed, 1 skipped).

## Customizable product short codes & line-by-line entry UI (2026-12-19)

- **Product short codes (`nmed/catalog/`, `nsuite_core/api.py`)**:
  - Added optional `Product.short_code` (`max_length=20`, blank default) with
    index `(tenant, short_code)` and conditional unique constraint
    `unique_product_short_code_per_tenant` (`short_code != ""`).
  - `ProductForm.clean_short_code` trims, uppercases, and validates
    case-insensitive uniqueness per tenant while allowing multiple blank codes.
  - Added `short_code` to `ProductListView.search_fields`, rendered a dedicated
    `Code` column with `.code-pill` badges in `product_list.html`, exposed
    `data-short-code` and `data-gst-rate` in `ProductSelect`, and included
    `short_code` in `ProductSerializer`.
  - Generated and applied `catalog.0003_product_short_code` to `nsuite_dev`.
- **Shared compact entry-table & floating quick-pick helper (`base.html`, `product_search_script.html`)**:
  - Added `.entry-table-wrap`, `.entry-table`, `.entry-row-group`,
    `.entry-code-input`, `.entry-row-meta`, `.shortcut-bar`, `.code-pill`,
    `.combo__code-badge`, and `.combo__menu--floating` CSS classes.
  - Upgraded `initProductSearch(select, codeInput, opts)` so dropdown menus
    float cleanly via viewport coordinates (never clipped by horizontal table
    scrolling), open **live while typing in the `Code` input** (anchored to
    whichever box is active), match exact/prefix short codes first (plus name
    and manufacturer fallback), support `ArrowUp`/`ArrowDown`/`Enter`/`Esc`,
    display `[CODE]` badges, sync `codeInput` bidirectionally, and flash/focus
    the next field on match.
- **Sales Bill & Purchase Entry tables (`billing/form.html`, `purchasing/form.html`)**:
  - Replaced tall stacked `.item-fieldset` rectangles with single-line
    horizontally scrollable spreadsheet tables (`#sales-lines-table` ~1208px,
    `#purchase-lines-table` ~1440px) using `table-layout: fixed`, explicit
    `<colgroup>` widths, sticky `#` (left) and remove (right) columns, visible
    horizontal scrollbars, `scroll-margin: 0 58px` so focused inputs never hide
    under sticky columns, and `38px` tall inputs. Each line uses one
    `<tbody class="entry-row-group">` with an optional collapsible meta/error
    sub-row.
  - Sales columns: `#`, `Code`, `Product`, `Batch (FEFO)`, `Qty`, `Free`,
    `Rate (₹)`, `Dis %`, live pre-GST `Amt (₹)`, and remove button.
  - Purchase columns: `#`, `Code`, `Product`, `Batch No`, `Expiry`, `MRP`,
    `Rate`, `Sale Rate`, `Qty`, `Free`, `Dis %`, `GST %` (placeholder dynamically
    shows product's default GST rate), and remove button.
  - Fixed CSS specificity so `.entry-table select` never overrides
    `.native-select-hidden` (`display: none !important` + `:not(.native-select-hidden)`),
    leaving only the single searchable product input per row.
  - Sales Bill now automatically preselects the first eligible batch (FEFO by
    `expiry_date`, with FIFO `created_at` tie-breaker), fills its default sale
    rate, shows when multiple batches exist or none are in stock, and jumps
    focus straight to `Qty` after code/Enter product selection.
  - Power-user keyboard workflow: `Code` + `Enter` picks product, preselects
    earliest batch, and jumps to `Qty` (Sales) or `Batch No` (Purchase); `Enter` on the last input of the last row appends a new
    row and focuses its `Code` input; `F2` searches product on active row;
    `Alt+N` adds a line; `Alt+S` finalises.
- **Verification**:
  - Added `test_product_short_code_normalization_uniqueness_and_search` in
    `nmed/catalog/test_masters.py` and line-table assertions in
    `nmed/billing/test_services.py` and `nmed/purchasing/tests.py`.
  - `ruff check d:\NSuit` passed (0 errors); `manage.py check --settings=config.settings.test` passed (0 issues).
  - SQLite tests across `nmed.catalog`, `nmed.billing`, `nmed.purchasing`, and
    `nsuite_core` passed (118 run, OK, 5 skipped).

## New Sales Bill UI redesign (2026-12-19)

- **Catalog widget (`nmed/catalog/widgets.py`)**:
  - Exposed `data-pack-display` on `ProductSelect` options (additive; existing
    `data-unit-label`, `data-short-code`, `data-gst-rate`, `data-is-composite`,
    and `data-components` preserved).
- **Billing view & detail banner (`nmed/billing/views.py`, `templates/nmed/billing/detail.html`)**:
  - Added read-only `next_bill_number_preview(tenant, bill_date)` helper using
    `InvoiceSequence` + `financial_year_for` (never locks or increments the
    sequence on GET) and passed `next_bill_number` into `SalesCreateView`.
  - Added `intent=print` handling on `SalesCreateView.post`: clicking
    **Generate & Print Bill** redirects to `sales_detail?print=1`, which shows
    a confirmation banner with direct **Print Bill** and **Download PDF**
    buttons. Standard POSTs (and `Alt+S`) still redirect to `sales_detail`.
  - `SalesPreviewView` JSON response keys were kept unchanged for exact test
    compatibility.
- **Styles (`templates/core/base.html`)**:
  - Added `.nsb-*` CSS classes (`.nsb-meta-card`, `.nsb-meta-grid`,
    `.nsb-lock-wrap`, `.nsb-items-card`, `.nsb-table`, `.nsb-bottom-grid`,
    `.nsb-stock-callout`, `.nsb-notes-row`, `.nsb-options`, `.nsb-summary-list`,
    `.nsb-grand-total`) reusing existing design tokens and `.sb-type-pill--base`
    / `.sb-type-pill--composite` pills.
- **New Sales Bill template (`templates/nmed/billing/form.html`)**:
  - Updated active sidebar block to `nav_quick_sales`.
  - Header: **New Sales Bill** title + agency subtitle, **Cancel** outline
    button, and **Generate & Print Bill** primary button with printer icon.
    (`Save Draft` was intentionally omitted rather than rendering a non-working
    button, as NMed currently finalizes sales directly.)
  - Top 4-column metadata card: searchable **Customer** combobox, locked
    read-only **Bill No** preview with lock icon, **Bill Date**, and
    **Payment Mode**.
  - **Bill Items** card (`#sales-lines-table`) with **+ Add Medicine / Box**
    button, columns `#`, `Code`, `Medicine & Pack Type` (with live blue Base /
    purple Composite pill badges), `Batch & Expiry` (FEFO preselected + inline
    availability hint or purple `FEFO kit` pill), `Qty`, `Free`, `Rate (₹)`,
    `Disc %`, live `GST %`, GST-inclusive live `Amount (₹)` (or tax-exclusive
    when Bill of Supply), and remove button. Total column width trimmed to
    ~1036px to fit desktop viewports without unnecessary horizontal scrolling.
  - Bottom 2-column split:
    - **Stock Impact & Notes**: dynamic light-blue **Auto-deduction** callout
      (counts standard items by unit + composite packs and total underlying
      units deducted; switches to amber warning when a batch is missing),
      **Notes** (`form.message`), and a collapsible **Invoice Options** panel
      (`invoice_type`, `bill_discount_pct`, `freight`, `adjustment`; auto-opens
      on errors or non-default values).
    - **Bill Summary**: `Subtotal`, red `-₹...` `Discount` when > 0, `CGST`/
      `SGST` (with half-rate label when uniform) or `IGST`, non-zero `Freight`/
      `Adjustment`/`Round-off`, soft-blue **Grand Total:** bar, projected
      customer balance, and credit-limit warning. Shows a live local estimate
      before a customer is chosen and switches to the server preview once set.
  - Preserved all keyboard shortcuts (`Code+Enter`, `F2`, `Alt+N`, `Enter`
    next/new row, `Alt+S`).
- **Verification**:
  - Updated `test_sales_form_starts_with_one_item` and added
    `test_bill_number_preview_and_generate_print_redirect` in
    `nmed/billing/test_services.py`.
  - Real browser end-to-end invoice test run against an isolated temporary
    SQLite database (synthetic `Medical Agency`, `Apollo Pharmacy`, `PCM`,
    `PCMB` 5x composite box, `AMX`; temporary server & DB cleaned up afterward;
    `nsuite_dev` untouched). Issues discovered and fixed:
    1. **Accidental form submission on `Code + Enter`**: typing a short code and
       pressing `Enter` could trigger an implicit `POST /billing/new/` submit
       (reloading the page with `Quantity: This field is required.`). Fixed in
       `product_search_script.html` and `billing/form.html` by calling
       `event.stopPropagation()`, deferring `onCodeMatched` focus movement with
       `setTimeout(..., 0)`, suppressing `Enter` `keypress` inside inputs, and
       guarding `submit` with `window.__nmedBlockSubmitUntil` (cleared on
       explicit `#submit-sale-btn` click / `Alt+S`). Re-verified: `PCM + Enter`
       and `PCMB + Enter` produce zero `POST /billing/new/` submits.
    2. **Premature `POST /billing/preview/` HTTP 400s**: added
       `canRequestServerPreview()` in `billing/form.html` so server previews
       only fire once a customer and complete lines exist; otherwise the local
       estimate renders cleanly. Re-verified: 0 failed network requests and 0
       console errors.
    3. **Rate input digit clipping & spinbuttons**: stripped redundant 3rd/4th
       trailing zeros in `fmtDefaultRate()` (`28.0000` → `28.00`, `140.0000` →
       `140.00`), hid native `<input type="number">` spinbuttons in `.nsb-table`,
       and cleared stale `.entry-errors` as soon as a row is edited.
    4. **Native `<select>` chevron rendering**: added custom right-aligned SVG
       chevrons (`appearance: none !important`), replaced `background:`
       shorthand with `background-color:` on `.nsb-field select`,
       `.nsb-table select`, `.entry-table select`, `.sb-select-pill select`, and
       `.control-pill select`, and switched `select:not(.native-select-hidden)`
       from `display: block` to `display: inline-block` to eliminate Chromium's
       wrapped native `▼` glyph. (The final `display: inline-block` edit was
       applied right after the last screenshot run and passed Ruff/check/tests;
       confirm visually in your browser.)
    5. **Desktop table fit (`1280×800`)**: trimmed `.nsb-table` `<colgroup>`
       widths (`min-width: 880px`, `Batch` widened to `182px`) and padding so
       all 11 columns fit cleanly with zero horizontal overflow at `1280px`.
    6. **Detail page polish (`billing/detail.html`)**: hid duplicate header
       `Print`/`PDF` buttons when `?print=1` shows the green confirmation
       banner, and added `white-space: nowrap` to `PACK`, `BATCH`, and `EXPIRY`
       so `BT-001` stays on a single line.
  - Verified live invoice creation (`INV-2026-27-0001`), GST math (`₹595.84` +
    `₹302.40` + `₹694.40`, Grand Total `₹1,593.00`), Stock Impact callout,
    and post-sale deductions (`BT-001`: 100 → 70 after 20 strips + 2×5
    composite boxes; `BT-014`: 60 → 50).
  - Final automated checks: `ruff check d:\NSuit` (0 errors), `manage.py check
    --settings=config.settings.test` (0 issues), and SQLite tests across
    `nmed.billing`, `nmed.catalog`, `nmed.inventory`, and `nmed.purchasing`
    (113 run, OK, 6 skipped).

## Collapsible sidebar & full-width Inventory table (2026-12-19)

- **Collapsible left-hand sidebar (`templates/core/base.html`)**:
  - Added a top-bar sidebar toggle button (`#sidebar-toggle`) beside the NMed
    brand mark and a footer collapse/expand button (`#sidebar-collapse-btn`)
    inside the sidebar.
  - Persists collapsed state via `localStorage` (`nmed_sidebar_collapsed`),
    applied immediately in `<head>` to avoid layout flash on reload.
  - When collapsed (`html.sidebar-collapsed`), the sidebar narrows from `236px`
    to `64px` icon-only mode (with `title` tooltips on every `.nav-item`) and
    `.content-wrap` smoothly expands to reclaim the extra `172px`.
  - Removed the `max-width: 1380px` cap on `.content-body` and tightened
    padding to `1.4rem 1.55rem` so wide tables use the full available width.
  - Wired `#sidebar-toggle` to slide the sidebar drawer open/closed on narrow
    mobile screens (`<= 480px`).
- **Compact Stock & Batches table (`templates/core/base.html`, `templates/nmed/inventory/product_list.html`)**:
  - Tightened `.sb-table` cell padding (`0.62rem/0.75rem` vertical, `0.55rem`
    horizontal, `1rem` outer edges), shrunk product thumbnails (`38px` → `32px`),
    compact `.sb-item-cell` (`min-width: 170px; max-width: 260px`), allowed
    `Unit Ratio` and secondary text lines to wrap cleanly, shortened
    `View Batches` → `Batches`, and set `.sb-actions` to `flex-wrap: wrap` so
    `Edit`, `Adjust`, `Batches`, and `Components` remain visible without forcing
    horizontal scroll.
- **Verification**:
  - `ruff check d:\NSuit` passed (0 errors); `manage.py check --settings=config.settings.test` passed (0 issues).
  - SQLite tests across `nmed.inventory`, `nsuite_core`, and `nmed.billing` passed (**85 run, OK, 3 skipped**).
  - Interactive browser verification on `/inventory/products/` was canceled by the user before completion.

## Suggested next steps

1. Complete onboarding, pagination, stronger regulatory validation and
   server-side typeahead for large catalogs.
2. Implement safe document cancellation/reversal and supplier returns from
   separately quarantined stock.
3. Implement deployment and field-order/mobile workflows.
4. Verify business rules with the agency and a tax professional before live use.

## Explicitly deferred by user

- Official GST filing formats and backups/S3 are skipped for now. Existing CSV
  working summaries remain available but are not official filing files.
