# API

NMed exposes a JWT-authenticated, tenant-scoped REST API built with Django
REST Framework and documented via drf-spectacular. All endpoints are mounted
under `/api/`.

> The API covers the same core workflows as the web UI (products, batches,
> parties, sales, purchases, returns, vouchers). Like the rest of the
> application, it is under active development — see
> [../memory.md](../memory.md) for current status.

## Interactive documentation

- **Swagger UI:** `/api/docs/`
- **OpenAPI schema:** `/api/schema/`

Start the dev server and open `http://127.0.0.1:8000/api/docs/` to browse
and try endpoints interactively.

## Authentication

Obtain a token pair with your Django username/password:

```http
POST /api/token/
Content-Type: application/json

{"username": "your-username", "password": "your-password"}
```

Response:

```json
{"refresh": "<refresh-token>", "access": "<access-token>"}
```

Send the access token on subsequent requests:

```http
GET /api/v1/products/
Authorization: Bearer <access-token>
```

Refresh an expired access token:

```http
POST /api/token/refresh/
Content-Type: application/json

{"refresh": "<refresh-token>"}
```

Your account must have an assigned agency (tenant) — `TenantJWTAuthentication`
rejects requests from users with no `tenant_id` with
`"An agency must be assigned to your account."` Token and authenticated
responses are sent with `Cache-Control: private, no-store`.

## Endpoints

All endpoints are tenant-scoped: a token only ever sees/creates records for
the authenticated user's agency.

| Method | Path | Description |
| --- | --- | --- |
| GET | `/api/v1/products/` | List active products |
| GET | `/api/v1/batches/` | List stock batches |
| GET | `/api/v1/parties/` | List customers/suppliers/doctors |
| GET, POST | `/api/v1/sales/` | List / create sales invoices |
| GET | `/api/v1/sales/<uuid:pk>/` | Sales invoice detail |
| GET, POST | `/api/v1/purchases/` | List / create purchase invoices |
| GET | `/api/v1/purchases/<uuid:pk>/` | Purchase invoice detail |
| GET, POST | `/api/v1/sales-returns/` | List / create sales (credit note) returns |
| GET, POST | `/api/v1/purchase-returns/` | List / create purchase (debit note) returns |
| GET, POST | `/api/v1/vouchers/` | List / create payment/receipt/refund vouchers |

### Permissions

- Read access (`GET`) requires an authenticated user with an assigned
  tenant.
- Posting sales/purchases/returns (`POST`) additionally requires the user
  be a superuser or have `can_post_invoices` (Admin or Billing Operator
  role).
- Posting vouchers (`POST`) additionally requires the user be a superuser
  or have `can_manage_payments` (Admin or Accountant role).

### Creating a sale

`POST /api/v1/sales/` posts a sale the same way the billing UI does —
through `nmed.billing.services.post_sale` — so stock deduction, FEFO batch
rules, GST calculation, ledger postings, and invoice numbering all go
through the same atomic, validated code path as the web form. Refer to the
request body schema in `/api/docs/` for the exact fields (customer, invoice
type, payment mode, and a list of line items with product/batch, unit,
quantities, rate, and discount).

The same pattern applies to purchases, sales/purchase returns, and
vouchers: each endpoint delegates to the matching `services.py` function
used by its web view, so API and UI writes share one source of truth for
business rules and guard rails.
