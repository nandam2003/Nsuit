# NMed SaaS Authentication & Multi-Tenancy Roadmap

This document tracks the **stackable, phase-by-phase plan** to turn NMed into a self-service SaaS product where users can sign up, create an agency, invite staff, and eventually subscribe to plans.

Each phase is designed to ship **independently and cleanly** — every subsequent phase layers strictly on top of the previous one without breaking existing functionality or requiring rework.

---

## Locked Decisions

| Decision | Choice |
| --- | --- |
| Org model to start | **1 user = 1 agency** in Phase 1–4; upgraded to multi-org `OrganizationMembership` in Phase 5 |
| Auth approach | **Simple custom Django views** (no `django-allauth` yet); matches existing server-rendered templates |
| Email verification UX | **Immediate onboarding with a persistent banner**; soft-gate invoice finalization and team invites until verified (Phase 3) |
| Email & billing providers | Env-swappable; **console email locally** and SMTP env vars in production; payment gateway deferred to Phase 7 |

---

## Phase Tracker

| Phase | Name | Status | Summary |
| --- | --- | --- | --- |
| **1** | Self-Service Sign-Up & Password Recovery | ✅ Implemented | Public `/signup/`, email-or-username login, password reset, minimal `Tenant` creation |
| **2** | Guided Agency Onboarding & Starter Data | ⏳ Planned | `/onboarding/` wizard, starter HSN seeding, redirect org-less users instead of 403 |
| **3** | Email Verification & Async Delivery | ⏳ Planned | Signed verification links, `django-q2` email delivery, banner + soft-gating |
| **4** | Team Invitations & Role Management | ⏳ Planned | Single-org invites, `/settings/team/`, role updates, last-admin guard |
| **5** | Multi-Org Membership & Org Switcher | ⏳ Planned | `OrganizationMembership` table, session/JWT active-org helper, switcher UI |
| **6** | Production SaaS Hardening & Private Storage | ⏳ Planned | Rate limiting, CAPTCHA, tenant-prefixed private S3/PDFs, `AuditLog`, `/admin/` lockdown |
| **7** | Plans, Trials, Billing & SaaS Ops | ⏳ Planned | `Plan` & `Subscription`, trial countdown, read-only downgrade mode, gateway webhooks |

---

## Phase 1 — Completed Details

**Goal:** Anyone can create an account and agency, sign in by email (or legacy username), and recover their password without `/admin/` intervention.

### Changes Made
- **Models & Constraints**
  - [`nsuite_core/models.py`](../nsuite/nsuite_core/models.py): normalized `User.email` on `save()` and added case-insensitive conditional unique constraint `unique_user_email_ci` (`Lower("email")` where `email != ""`, preserving compatibility with legacy/test users that have blank email).
  - [`nmed/tenants/models.py`](../nsuite/nmed/tenants/models.py): made `Tenant.address` and `Tenant.phone` optional (`blank=True, default=""`) so signup can create a minimal agency with just its name.
- **Auth Backend & Forms**
  - [`nsuite_core/auth_backends.py`](../nsuite/nsuite_core/auth_backends.py): `EmailOrUsernameBackend` authenticates by case-insensitive email first, then username (keeping legacy accounts, Django `/admin/`, and DRF `/api/token/` compatible), with dummy password hashing on miss.
  - [`nsuite_core/forms.py`](../nsuite/nsuite_core/forms.py): `EmailOrUsernameAuthenticationForm`, `SignupForm` (with `generate_unique_username()`), `NMedPasswordResetForm`, `NMedSetPasswordForm`.
- **Views, URLs & Middleware**
  - [`nsuite_core/views.py`](../nsuite/nsuite_core/views.py): `NMedLoginView`, `SignupView` (atomically creates `Tenant` + `ADMIN` user with `is_staff=False`, catches `IntegrityError` on concurrent duplicate signups, logs user in), and styled password reset views.
  - [`nsuite_core/urls.py`](../nsuite/nsuite_core/urls.py): added `/signup/`, `/password-reset/`, `/password-reset/done/`, `/password-reset/confirm/<uidb64>/<token>/`, `/password-reset/complete/`.
  - [`nsuite_core/middleware.py`](../nsuite/nsuite_core/middleware.py): extended `private, no-store` cache headers to `/login/`, `/signup/`, and `/password-reset/*`.
- **Settings & Environment**
  - [`config/settings/base.py`](../nsuite/config/settings/base.py): registered `AUTHENTICATION_BACKENDS` and env-driven `EMAIL_*` settings (defaults to console backend when `EMAIL_HOST` is blank, SMTP when set).
  - [`.env.example`](../.env.example): documented optional email variables.
- **Templates**
  - Shared card layout: [`templates/core/auth_base.html`](../nsuite/templates/core/auth_base.html).
  - Updated [`templates/core/login.html`](../nsuite/templates/core/login.html) with **Email or username**, **Forgot password?**, and **Create an account**.
  - Added `signup.html`, `password_reset.html`, `password_reset_done.html`, `password_reset_confirm.html`, `password_reset_complete.html`, plus `emails/password_reset_subject.txt` and `emails/password_reset_email.txt`.
- **Tests**
  - [`nsuite_core/test_auth_signup.py`](../nsuite/nsuite_core/test_auth_signup.py): covers signup, case-insensitive duplicate prevention, DB constraint with blank emails, local-part username collisions, password validation, email + legacy username login, authenticated redirects, `no-store` headers, and full password reset flow (including non-enumeration and single-use tokens).

### Applying Migrations on Existing Databases
Run from `D:\NSuit\nsuite`:
1. `python manage.py migrate`
2. If an existing database already contains duplicate non-empty emails (case-insensitively), deduplicate them before applying the `nsuite_core` migration.

---

## Upcoming Phases (Execution Checklists)

### Phase 2 — Guided Agency Onboarding & Starter Data
**Stacking point:** Builds directly on Phase 1's minimal `Tenant` creation (`address=""`, `phone=""`).
- [ ] Add `onboarding_completed_at` (nullable `DateTimeField`) to `Tenant`.
- [ ] Create `/onboarding/` wizard reusing `TenantProfileForm` and `validate_identity_fields`:
  1. Agency Identity (legal name, address, phone, state code, GSTIN, DL 20B/21B).
  2. Invoice & Expiry Defaults (series prefixes, default invoice type, warning thresholds, bank details).
  3. One-click Starter HSN Seeding (common pharma `HsnCode` entries per tenant).
- [ ] Add skippable dashboard **Setup Checklist** card until completed.
- [ ] Update `TenantRequiredMixin` and `DashboardView` to redirect org-less authenticated users to `/onboarding/create-organization/` instead of 403 / blank page.
- [ ] **Done when:** New agencies complete GST/DL setup and seed starter HSN codes in minutes without touching `/admin/`.

### Phase 3 — Email Verification & Async Delivery (Soft-Gating)
**Stacking point:** Uses Phase 1's email backend and Phase 2's onboarding flow.
- [ ] Add `email_verified_at` (nullable `DateTimeField`) to `User`.
- [ ] Add `/verify-email/<token>/` (signed, expiring, single-use token) and `/resend-verification/`.
- [ ] Route verification and password reset emails through `django-q2` async tasks.
- [ ] Add persistent **Verify your email** banner with resend action in `base.html`.
- [ ] Soft-gate **sales/purchase invoice finalization** (and expose a reusable `require_verified_email` helper for Phase 4 invites).
- [ ] Add management command or helper to mark existing/dev users verified.
- [ ] **Done when:** Unverified users onboard smoothly, see the banner, cannot finalize invoices, and unlock immediately upon verifying.

### Phase 4 — Team Invitations & Role Management (Single-Org)
**Stacking point:** Builds on `1 user = 1 agency` and Phase 3's verification gate.
- [ ] Add `OrganizationInvitation` (`TenantModel`) with `email`, `role`, hashed token, `invited_by`, `expires_at`, `accepted_at`, `status`, unique active pending invite per `(tenant, email)`.
- [ ] Add `/settings/team/` (`ADMIN` only): list members + pending invites, send invite (gated by verified email), change role, deactivate member, revoke/resend invite.
- [ ] Add `/invites/<token>/`: new emails create `User` tied to invited `Tenant` with `email_verified_at` pre-set; existing emails get a clear single-org message (upgraded in Phase 5).
- [ ] Guard against removing, deactivating, or demoting the **last active `ADMIN`**.
- [ ] **Done when:** A verified agency admin can onboard billing/accountant/readonly staff safely.

### Phase 5 — Multi-Org Membership & Org Switcher
**Stacking point:** Upgrades Phase 1/4's `User.tenant` + `User.role` without touching ERP business models.
- [ ] Add `OrganizationMembership` (`user`, `tenant`, `role`, `is_active`, `joined_at`, `invited_by`), unique `(user, tenant)`.
- [ ] Data migration backfilling existing `User.tenant`/`User.role` rows.
- [ ] Centralize active-org resolution (`session["active_tenant_id"]` for web, `tenant_id` JWT claim for API) across `TenantContextMiddleware`, `tenant_context`, `permissions.py`, and `TenantJWTAuthentication`.
- [ ] Add top-bar org switcher dropdown (shown when user has 2+ orgs) and `/organizations/new/`.
- [ ] Upgrade `/invites/<token>/` so existing users can join a second agency.
- [ ] **Done when:** One user can belong to and switch between multiple agencies safely on both web and API.

### Phase 6 — Production SaaS Hardening & Private Storage
- [ ] Rate limiting on `/login/`, `/signup/`, `/password-reset/`, `/resend-verification/`, `/invites/`, `/api/token/` (plus optional Turnstile/reCAPTCHA on signup).
- [ ] Tenant-prefixed private media/PDF storage (S3/R2) served via authenticated views or signed URLs.
- [ ] Security `AuditLog` for account, role, invite, and org profile events.
- [ ] Restrict `/admin/` exposure in production; verify SaaS signups always have `is_staff=False`.
- [ ] Expand cross-tenant security tests (invite tampering, org switching, unverified gates, JWT claims).

### Phase 7 — Plans, Trials, Billing & SaaS Ops
- [ ] Decoupled `Plan` and `Subscription` models (`TRIALING`, `ACTIVE`, `PAST_DUE`, `CANCELLED`).
- [ ] Central entitlement helper enforcing seat limits, monthly invoice caps, and feature flags.
- [ ] Auto-start free trial on new org creation with countdown banner.
- [ ] **Read-only grace mode** on expiry (view/export GST data still allowed; posting/invites blocked).
- [ ] Payment gateway webhooks (Razorpay for India/INR or Stripe).
- [ ] Staff-only SaaS ops dashboard (orgs, active users, trial/subscription status).

---

## Optional Future Enhancements (Post-Phase 7)
- Social login (Google OAuth) & MFA (2FA / TOTP)
- Swapping SMTP env vars to Resend / AWS SES
- PostgreSQL Row-Level Security (RLS) as defense-in-depth beneath `TenantManager`
