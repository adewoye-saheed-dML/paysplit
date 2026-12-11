# PaySplit Backend API

PaySplit is a fintech salary-splitting backend API and core financial engine built with **Python 3.12**, **Django 5.2**, **Django REST Framework**, **PostgreSQL 16**, **Paystack (Test Mode)**, **Dojah (Sandbox)**, and **Brevo**.

Salaried users register and verify their email, complete regional KYC (BVN/NIN + liveness and selfie match), receive a dedicated Paystack Virtual Collection Account (DVA), configure purpose-based **Wallets**, external **Beneficiaries**, and prioritized **Split Rules** (fixed amount or percentage), and have confirmed incoming salaries automatically split with an immutable **double-entry ledger**, strict idempotency, retryable outbound transfers, provider reconciliation, PDF/CSV receipts and statements, deduplicated notifications, and a separate RBAC-protected **Admin Portal API**.

---

## Quick Links

| Resource | Link |
| --- | --- |
| **Live Deployment (Render)** | `https://paysplit-api-k9xi.onrender.com` |
| **Interactive Swagger UI** | `https://paysplit-api-k9xi.onrender.com/api/docs/` |
| **ReDoc API Documentation** | `https://paysplit-api-k9xi.onrender.com/api/redoc/` |
| **Health Probes** | `/health/live` · `/health/ready` |
| **OpenAPI 3.0.3 Specification** | [`openapi.yaml`](openapi.yaml) |
| **Postman Collection** | [`postman/PaySplit.postman_collection.json`](postman/PaySplit.postman_collection.json) |
| **cURL Walkthrough** | [`docs/curl-examples.md`](docs/curl-examples.md) |
| **Tool & Architecture Writeup** | [`docs/TOOL_CHOICES.md`](docs/TOOL_CHOICES.md) |
| **Demo Video (3–5 min)** | [`https://youtu.be/NwOZuO-jHx4`](https://youtu.be/NwOZuO-jHx4) |

---

## System Architecture

PaySplit isolates every external provider behind **Ports & Adapters** (`typing.Protocol` interfaces + routers). Core financial apps (`ledger`, `splits`, `wallets`, `transactions`, `core`) never import Paystack, Dojah, or Brevo SDKs directly.

![PaySplit Backend API Architecture](docs/architecture.png)

### End-to-End Salary Ingestion, Split & Transfer Flow

```mermaid
sequenceDiagram
    autonumber
    participant PS as Paystack (Test Mode)
    participant API as Django DRF API
    participant LED as Double-Entry Ledger
    participant ENG as Pure Split Engine
    participant DB as PostgreSQL 16

    PS->>API: POST /api/v1/webhooks/paystack (HMAC SHA-512)
    API->>DB: Verify signature & dedupe in WebhookEvent
    API->>PS: GET /transaction/verify/:reference
    PS-->>API: Verified confirmed payment (amount_minor, fee_minor)
    API->>LED: Debit PAYSTACK_CASH (+ PROVIDER_FEES), Credit USER_SALARY
    API->>DB: Lock USER_SALARY & SalaryPayment (SELECT FOR UPDATE)
    API->>ENG: plan_split(base_minor, available_minor, active_rules)
    ENG-->>API: Ordered PlannedAllocations + unallocated remainder
    loop Each planned allocation
        alt Wallet destination
            API->>LED: Debit USER_SALARY, Credit USER_WALLET
        else Beneficiary destination
            API->>LED: Debit USER_SALARY, Credit TRANSFERS_IN_FLIGHT
            API->>DB: Create Transfer(status=queued, ref=ps-<exec>-<rule>)
        end
    end
    API->>PS: After transaction.on_commit(): POST /transfer (idempotent ref)
    PS-->>API: Async transfer.success / transfer.failed / transfer.reversed
    API->>LED: Settle (TRANSFERS_IN_FLIGHT -> PAYSTACK_CASH) or Release back to USER_SALARY
```

### Outbound Transfer Monotonic State Machine

Implemented in [`apps/payments/services.py`](apps/payments/services.py) (`ALLOWED_TRANSFER_TRANSITIONS`). Once a transfer reaches a terminal state (`failed`, `reversed`), it never regresses; `success` may only transition to `reversed` via an authoritative provider reversal event.

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> pending : Accepted by provider
    queued --> retrying : Explicit retryable failure
    queued --> unknown : Network/read timeout
    queued --> success : Immediate settlement
    queued --> failed : Non-retryable failure / max attempts
    retrying --> pending : Retry accepted (same ref)
    retrying --> unknown : Timeout on retry
    retrying --> success : Retry settled
    retrying --> failed : Exhausted retries (5 attempts)
    unknown --> pending : Reconciled via GET /transfer/verify
    unknown --> retrying : Not found at provider (safe to retry)
    unknown --> success : Reconciled as settled
    unknown --> failed : Reconciled as failed
    pending --> success : Webhook / verify settled
    pending --> failed : Webhook / verify failed
    pending --> reversed : Provider reversal
    pending --> unknown : Verification timeout
    success --> reversed : Compensating reversal entry
    failed --> [*]
    reversed --> [*]
```

### Ports & Adapters Isolation Layer

| Domain | Port Interface | Router | Active Implementation |
| --- | --- | --- | --- |
| **KYC / Verification** | `VerificationProvider` ([`apps/kyc/ports.py`](apps/kyc/ports.py)) | `verification_provider_for()` ([`apps/kyc/router.py`](apps/kyc/router.py)) | `DojahProvider` ([`apps/kyc/dojah.py`](apps/kyc/dojah.py)) for `NG` (BVN/NIN + liveness + selfie match) |
| **Payments & Payouts** | `PaymentProvider` ([`apps/payments/ports.py`](apps/payments/ports.py)) | `payment_provider_for()` ([`apps/payments/router.py`](apps/payments/router.py)) | `PaystackProvider` ([`apps/payments/paystack/adapter.py`](apps/payments/paystack/adapter.py)) |
| **Transactional Email** | Django `EMAIL_BACKEND` | [`apps/notifications/email.py`](apps/notifications/email.py) | `anymail.backends.brevo.EmailBackend` (Brevo HTTPS API) |

### Repository & Application Structure

```text
paysplit/
├── config/                    # settings.py, settings_test.py, urls.py, wsgi.py, asgi.py
├── apps/
│   ├── core/                  # Integer money helpers, Fernet crypto, KYC eligibility & limits,
│   │                          # IdempotencyRecord, unified error envelope, health checks,
│   │                          # X-Request-ID & PII-redacting JSON logs, cron tick runner
│   ├── accounts/              # Custom User (customer/admin), OneTimeToken (SHA-256), JWT auth,
│   │                          # profile, expected salary day, onboarding status, export, closure
│   ├── kyc/                   # VerificationProvider port, regional router, Dojah adapter,
│   │                          # KycVerification & redacted KycAttempt audit history
│   ├── payments/              # PaymentProvider port, Paystack adapter/client, SalaryAccount,
│   │                          # SalaryPayment, Transfer state machine, WebhookEvent, reconciliation
│   ├── wallets/               # Purpose-based internal Wallets + Wallet-to-Salary moves
│   ├── beneficiaries/         # Bank directory, NUBAN resolution, encrypted Beneficiaries
│   ├── splits/                # Pure plan_split() engine, SplitRule, SplitExecution, SplitAllocation
│   ├── ledger/                # Immutable double-entry LedgerAccount, JournalEntry, JournalLine
│   ├── transactions/          # FinancialTransaction history, Dashboard, PDF receipts, CSV/PDF statements
│   ├── notifications/         # Deduplicated in-app Notification + email outbox + preferences
│   ├── audit/                 # Append-only immutable AuditLog
│   └── adminpanel/            # Admin auth, platform stats, user/execution inspection, AdminPayinRun
├── templates/emails/          # 14 transactional email templates
├── tests/                     # 22 pytest tests covering engine, ledger, KYC, splits, admin & edge cases
├── docs/                      # architecture.png, tools-ecosystem.png, TOOL_CHOICES.md, curl-examples.md
├── postman/                   # PaySplit.postman_collection.json
├── openapi.yaml               # Generated & validated OpenAPI 3.0.3 contract
├── render.yaml / build.sh     # Render free-tier Blueprint & build pipeline
├── docker-compose.yml         # Local PostgreSQL 16 setup
└── .github/workflows/ci.yml   # GitHub Actions CI (Django checks, OpenAPI validation, pytest on Postgres 16)
```

---

## Core Engineering Guarantees

### 1. Integer Minor Units & Safe Rounding ([`apps/core/money.py`](apps/core/money.py))
- All amounts are stored as `BigIntegerField` in integer minor units (**kobo** for `NGN`, `amount_minor`), with explicit 3-letter `currency`. Floating-point arithmetic is never used for money.
- Percentage split rules are stored as integer **basis points** (`percentage_bps`, `1..10000`, where `1000 = 10%`).
- Percentage calculations use integer **floor division** (`(amount_minor * bps) // 10_000`), ensuring rounding can never over-allocate funds; any sub-kobo remainder remains in the user's salary account.

### 2. Immutable Double-Entry Ledger ([`apps/ledger/`](apps/ledger/))
- Every money movement posts a balanced `JournalEntry` (`SUM(debits) == SUM(credits)`, single currency, >= 2 lines, idempotent by unique `reference`).
- `JournalEntry` and `JournalLine` enforce immutability in `save()` and `delete()` (`RuntimeError`), and a database `CheckConstraint` (`journal_line_one_side_positive`) guarantees every line has strictly one positive side.
- Account and wallet balances are **always derived** from `JournalLine` sums (never mutated in place):
  - **System accounts:** `PAYSTACK_CASH` (`asset`), `TRANSFERS_IN_FLIGHT` (`liability`), `PROVIDER_FEES` (`expense`)
  - **User accounts:** `USER_SALARY:<user_id>` (`liability`), `USER_WALLET:<wallet_id>` (`liability`)

| Financial Event | Debit Account(s) | Credit Account(s) |
| --- | --- | --- |
| **Salary received** | `PAYSTACK_CASH` (+ `PROVIDER_FEES` if fee > 0) | `USER_SALARY:<user_id>` |
| **Wallet allocation** | `USER_SALARY:<user_id>` | `USER_WALLET:<wallet_id>` |
| **Beneficiary transfer reserved** | `USER_SALARY:<user_id>` | `TRANSFERS_IN_FLIGHT` |
| **Beneficiary transfer settled** | `TRANSFERS_IN_FLIGHT` | `PAYSTACK_CASH` |
| **Beneficiary transfer failed (pre-settlement)** | `TRANSFERS_IN_FLIGHT` | `USER_SALARY:<user_id>` |
| **Beneficiary transfer reversed (post-settlement)** | `PAYSTACK_CASH` | `USER_SALARY:<user_id>` |
| **Wallet → Salary Account (internal move)** | `USER_WALLET:<wallet_id>` | `USER_SALARY:<user_id>` |

### 3. Deterministic Pure Split Engine ([`apps/splits/engine.py`](apps/splits/engine.py))
- Zero Django ORM, database, or provider imports — testable as pure Python functions.
- **One rule per destination:** Enforced at the PostgreSQL level via partial unique constraints (`one_rule_per_wallet`, `one_rule_per_beneficiary` where `is_deleted=False`).
- **Priority & tie-breaking:** Rules execute in ascending priority order (`1` highest to `10` lowest); equal priorities tie-break by earliest `created_at`, then `rule_id`.
- **Percentage base:** Percentage rules always compute against the **original confirmed salary (`base_minor`)**, never the remaining balance after higher-priority rules run.
- **Insufficient funds:** If remaining funds cannot cover a rule's full requested amount, the entire rule is **skipped** (`insufficient_funds`, never partially fulfilled), recording `requested_minor` and `available_before_minor`, and evaluation continues to lower-priority rules.
- **Remainder:** Unallocated funds always remain in `USER_SALARY` and are never automatically swept elsewhere.
- **Historical snapshots:** `SplitAllocation` stores immutable snapshots (`rule_name`, `priority`, `method`, `allocation_value`, `destination_type`, `destination_label`) so editing or deleting a rule/destination never alters historical execution breakdowns.

### 4. Scheduling, Concurrency, Idempotency & Reconciliation
- **Informational salary date:** `expected_salary_day` (`1–31`, clamped to the last day of shorter months) displays the next expected salary/split date and triggers upcoming reminders, but **never** triggers a financial split without a confirmed incoming payment.
- **No duplicate splits:**
  - Partial unique constraint `one_auto_execution_per_cycle` prevents duplicate automatic splits per `(user, pay_cycle)`.
  - `select_for_update()` row locks on `LedgerAccount` and `SalaryPayment` prevent concurrent double-allocation.
  - Manual `POST /api/v1/splits/run-now` splits only eligible, previously unallocated confirmed salary funds.
- **Request idempotency ([`apps/core/idempotency.py`](apps/core/idempotency.py)):** Money-moving `POST` endpoints (`splits/run-now`, `wallets/<id>/move-to-salary`, `admin/payin-runs`) require an `Idempotency-Key` header. Replaying the same key with the same SHA-256 payload hash returns the cached response; replaying with a different payload returns `409 idempotency_conflict`.
- **Safe transfer retries & callbacks:** Each outbound transfer carries a deterministic reference reused on every retry. Network/read timeouts transition to `unknown` and are reconciled via `GET /transfer/verify/:reference` before retrying. Retryable failures back off over `[1, 5, 15, 30, 60]` minutes up to `5` attempts.
- **Provider & ledger reconciliation ([`apps/payments/reconciliation.py`](apps/payments/reconciliation.py)):** Compares Paystack transactions and transfers against local records, auto-heals missed local pay-ins, verifies `SUM(debits) == SUM(credits)`, non-negative liability balances, and `TRANSFERS_IN_FLIGHT == active_transfers`, and surfaces discrepancies as `ReconciliationIssue` rows for admin resolution.

---

## Security, Privacy, Notifications & Observability

- **Authentication & RBAC:** Custom `User` model (`role = customer | admin`), stateless JWT access tokens (`15 min` default) + rotating, blacklisted refresh tokens (`7 days`), SHA-256-hashed one-time tokens (`24h` email verification, `30m` password reset), and refresh-token revocation on password reset. Customer tokens cannot access `/api/v1/admin/*` endpoints and vice versa.
- **Backend KYC Gating & Tiered Limits ([`apps/core/eligibility.py`](apps/core/eligibility.py)):**
  - Unverified users may register, verify email, access the dashboard, and configure Wallets, Beneficiaries, and draft Split Rules, but backend service guards block rule activation, split execution, transfers, and wallet-to-salary moves until `kyc.status == "approved"` and `salary_account.status == "active"`.
  - **Tiered limits:** Unverified = `₦0` per transfer / `₦0` daily outflow; Verified = `₦1,000,000` (`100_000_000` kobo) per transfer / `₦5,000,000` (`500_000_000` kobo) daily outflow (calculated in the user's timezone).
- **PII & Data Hygiene:**
  - BVN/NIN and beneficiary bank account numbers are encrypted at rest with **Fernet** (`cryptography.fernet`) and returned masked (`******1234`) in API responses.
  - Raw liveness selfie images and full provider PII payloads are never stored in the database.
  - Users can export their masked account data via `GET /api/v1/me/export` and soft-close zero-balance accounts via `DELETE /api/v1/me` (blocked with `409` while balances > 0, preserving financial records).
- **Rate Limiting:** DRF scoped throttles — `user: 120/min`, `anon: 30/min`, `auth: 10/min`, `otp: 5/hour`, `money: 20/min`.
- **Immutable Audit Log ([`apps/audit/models.py`](apps/audit/models.py)):** Append-only `AuditLog` recording actor, role, action, target, metadata, IP, and user agent for logins, verification, rule changes, disbursements, wallet moves, and admin actions.
- **Notifications & 14 Transactional Email Templates ([`templates/emails/`](templates/emails/)):** Deduplicated in-app `Notification` records with a Brevo email outbox automatically retried on cron tick:
  - `welcome`, `verify_email`, `password_reset`, `password_changed`, `new_login`, `kyc_result`, `salary_account_ready`, `salary_received`, `split_executed`, `split_not_run`, `disbursement_receipt`, `transfer_failed`, `upcoming_split`, `monthly_summary`.
  - Users can toggle optional emails (`email_salary_received`, `email_split_summary`, `email_upcoming_split`); security, verification, and failure alerts remain mandatory.
- **Receipts & Statements ([`apps/transactions/`](apps/transactions/)):** Downloadable transaction receipts (`json` / `pdf` via `reportlab`) for completed transactions and reconciled account statements (`csv` / `pdf` / `json`) with opening/closing balances and period totals.
- **Observability:** Structured JSON logging (`python-json-logger`) with per-request `X-Request-ID` header correlation and `RedactingFilter` (scrubs sensitive keys and 10–11 digit NUBAN/BVN/NIN strings), Sentry SDK integration (v2 & v3 compatible with PII collection disabled), and `/health/live` + `/health/ready` health checks.

---

## Implemented PRD Coverage & Scope Boundaries

### Functional Requirements Implemented (`FR-01` – `FR-33`)
- **Auth & Onboarding (`FR-01` – `FR-03`, `FR-08`, `FR-25`):** Registration, email verification & resend, JWT login/refresh/logout, password forgot/reset/change, country & E.164 phone validation (`phonenumbers`), expected salary day (`1–31`), onboarding progress, data export, and zero-balance soft account closure.
- **Regional KYC & Eligibility (`FR-04` – `FR-06`):** Regional KYC config (`GET /api/v1/kyc/config`), Nigeria `NG` Dojah BVN or NIN lookup + liveness + selfie match, webhook handling, normalized KYC states (`not_started`, `in_progress`, `pending_review`, `action_required`, `approved`, `rejected`, `reverification_required`), backend eligibility guards, and tiered outflow limits. *(International KYC adapters plug into `VerificationProvider` + `apps/kyc/router.py`; `NG` is the active v1 launch region.)*
- **Dedicated Salary Account (`FR-07`):** Automatic Paystack DVA provisioning upon KYC approval (plus manual retry endpoint `POST /api/v1/salary-account/provision`), signed webhook ingestion, and server-side Paystack transaction verification.
- **Wallets & Beneficiaries (`FR-09` – `FR-13`):** 8 Wallet categories (`savings`, `emergency`, `rent`, `bills`, `education`, `travel`, `investment`, `other`), optional informational target amounts & progress tracking, Wallet-to-Salary internal movement with preview & idempotency (`FR-11`), 7 Beneficiary categories (`family`, `personal`, `rent`, `utilities`, `education`, `bills`, `other`), Paystack bank listing & NUBAN account-name resolution, and recipient registration.
- **Split Rules & Execution (`FR-14` – `FR-20`):** Fixed/percentage rules, 1–10 priority, max 1 rule per destination, draft/active/paused lifecycle, reconfigure/edit/pause/resume/delete, preview, automatic split on confirmed salary, manual `Run Now`, insufficient-funds skip handling, and immutable split execution history.
- **Dashboard, Transactions, Receipts, Statements & Notifications (`FR-21` – `FR-24`):** Financial dashboard summary, filterable/searchable transaction history, JSON/PDF receipts, CSV/PDF/JSON statements, in-app notifications, email preferences, and transactional emails.
- **Security, Ledger, Reliability & Admin Portal (`FR-26` – `FR-33`):** Object-level customer isolation, double-entry ledger, duplicate prevention & transfer retries, separate admin auth/profile/password reset, platform stats, searchable users with pay-in eligibility flag, salary transaction & execution inspection, admin-initiated sandbox pay-ins (`AdminPayinRun`), reconciliation issue resolution, and audit log viewing.

### Explicitly Out of Scope for v1 (per PRD §6.2)
- Linking personal external bank accounts as an alternative salary funding source (funding is via the dedicated virtual collection account only).
- Manual external funding of Wallets or direct external withdrawals from Wallets (funds move `Wallet → Salary Account` internally).
- Weekly, fortnightly, or arbitrary split schedules, sender/minimum-amount split conditions, auto-sweeping unallocated remainders, and lending/investment/credit products.

---

## API Conventions & Endpoint Reference

- **Base URL:** `/api/v1/`
- **Authentication:** `Authorization: Bearer <access_token>`
- **Money & Percentages:** Integer `amount_minor` (kobo) + `currency` (`"NGN"`); `percentage_bps` (`1000 = 10%`)
- **Uniform Error Envelope:** `{"error": {"code": "...", "message": "...", "details": {...}}}`
- **Idempotency:** Required `Idempotency-Key` header on `POST /api/v1/splits/run-now`, `POST /api/v1/wallets/{wallet_id}/move-to-salary`, and `POST /api/v1/admin/payin-runs`

<details>
<summary><strong>View All Implemented API Endpoints (76 routes)</strong></summary>

#### Health & OpenAPI Docs
| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/health/live` | Liveness probe |
| `GET` | `/health/ready` | Readiness probe (DB connectivity + global ledger invariant) |
| `GET` | `/api/schema/` | OpenAPI 3 JSON/YAML schema |
| `GET` | `/api/docs/` | Interactive Swagger UI |
| `GET` | `/api/redoc/` | ReDoc documentation |

#### Customer Auth, Profile & Account
| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/api/v1/auth/register` | Register customer & send verification email |
| `POST` | `/api/v1/auth/verify-email` | Verify email with one-time token |
| `POST` | `/api/v1/auth/resend-verification` | Re-issue verification email (rate-limited) |
| `POST` | `/api/v1/auth/login` | Sign in & receive JWT access/refresh pair |
| `POST` | `/api/v1/auth/token/refresh` | Rotate refresh token & issue new access token |
| `POST` | `/api/v1/auth/logout` | Blacklist refresh token |
| `POST` | `/api/v1/auth/password/forgot` | Request password reset email |
| `POST` | `/api/v1/auth/password/reset` | Complete reset & revoke active refresh tokens |
| `POST` | `/api/v1/auth/password/change` | Change password while authenticated |
| `GET`, `PATCH`, `DELETE` | `/api/v1/me` | View/update user profile or soft-close zero-balance account |
| `PUT` | `/api/v1/me/profile` | Set country & validate E.164 phone number |
| `PUT` | `/api/v1/me/salary-date` | Set/update expected monthly salary day (`1–31`) |
| `GET` | `/api/v1/me/onboarding` | Onboarding progress & next required step |
| `GET` | `/api/v1/me/limits` | Current KYC tier, per-transfer & daily outflow limits |
| `GET` | `/api/v1/me/export` | Export user data with masked PII |

#### KYC, Salary Account & Webhooks
| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/api/v1/kyc` | Current KYC status, masked ID & attempt history |
| `GET` | `/api/v1/kyc/config` | Regional KYC requirements for user's country |
| `POST` | `/api/v1/kyc/identity` | Submit Nigeria BVN or NIN to Dojah |
| `POST` | `/api/v1/kyc/liveness` | Submit base64 selfie for liveness + photo match |
| `POST` | `/api/v1/webhooks/dojah` | Inbound Dojah KYC webhook (HMAC SHA-256) |
| `GET` | `/api/v1/salary-account` | View dedicated virtual collection account & balance |
| `POST` | `/api/v1/salary-account/provision` | Provision or retry Paystack DVA (requires approved KYC) |
| `POST` | `/api/v1/webhooks/paystack` | Inbound Paystack webhook (HMAC SHA-512) |

#### Wallets, Banks & Beneficiaries
| Method | Path | Description |
| --- | --- | --- |
| `GET`, `POST` | `/api/v1/wallets` | List or create purpose-based Wallets |
| `GET`, `PATCH`, `DELETE` | `/api/v1/wallets/{wallet_id}` | Inspect (with target progress & linked rule), edit, or archive zero-balance Wallet |
| `GET` | `/api/v1/wallets/{wallet_id}/transactions` | Paginated Wallet transaction history |
| `POST` | `/api/v1/wallets/{wallet_id}/move-to-salary/preview` | Preview Wallet → Salary Account move |
| `POST` | `/api/v1/wallets/{wallet_id}/move-to-salary` | Execute Wallet → Salary Account move (`Idempotency-Key`) |
| `GET` | `/api/v1/banks` | List supported Nigerian banks from Paystack |
| `POST` | `/api/v1/banks/resolve` | Resolve bank account name via Paystack |
| `GET`, `POST` | `/api/v1/beneficiaries` | List or create Beneficiaries (validates & registers Paystack recipient) |
| `GET`, `PATCH`, `DELETE` | `/api/v1/beneficiaries/{beneficiary_id}` | Inspect (masked account + linked rule), edit, or archive Beneficiary |
| `GET` | `/api/v1/beneficiaries/{beneficiary_id}/transfers` | Paginated Beneficiary transfer history |

#### Split Rules & Executions
| Method | Path | Description |
| --- | --- | --- |
| `GET`, `POST` | `/api/v1/split-rules` | List (filter by status) or create a draft Split Rule |
| `GET`, `PATCH`, `DELETE` | `/api/v1/split-rules/{rule_id}` | Inspect, reconfigure, or soft-delete a Split Rule |
| `POST` | `/api/v1/split-rules/{rule_id}/activate` | Activate draft rule (requires KYC + active salary account) |
| `POST` | `/api/v1/split-rules/{rule_id}/resume` | Resume paused rule |
| `POST` | `/api/v1/split-rules/{rule_id}/pause` | Pause active rule |
| `GET` | `/api/v1/split-rules/{rule_id}/executions` | Execution allocation history for a specific rule |
| `GET` | `/api/v1/splits/next` | Next expected salary & split date estimate |
| `GET` | `/api/v1/splits/preview` | Dry-run preview of active rules against available unallocated salary |
| `POST` | `/api/v1/splits/run-now` | Trigger manual split of unallocated salary (`Idempotency-Key`) |
| `GET` | `/api/v1/splits/executions` | Paginated split execution history |
| `GET` | `/api/v1/splits/executions/{execution_id}` | Detailed per-rule breakdown of a split execution |

#### Dashboard, Transactions, Receipts, Statements & Notifications
| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/api/v1/dashboard` | Salary balance, period totals, wallet balances, recent activity & onboarding prompts |
| `GET` | `/api/v1/transactions` | Filter (`type`, `status`, `wallet`, `beneficiary`, `from`, `to`) & search transactions |
| `GET` | `/api/v1/transactions/{reference}` | Transaction detail view |
| `GET` | `/api/v1/transactions/{reference}/receipt` | Completed transaction receipt (`?format=json` or `?format=pdf`) |
| `GET` | `/api/v1/statements` | Reconciled account statement (`?from=...&to=...&format=csv\|pdf\|json`) |
| `GET` | `/api/v1/notifications` | Paginated in-app notifications & unread count |
| `POST` | `/api/v1/notifications/read-all` | Mark all notifications read |
| `POST` | `/api/v1/notifications/{notification_id}/read` | Mark single notification read |
| `GET`, `PUT` | `/api/v1/me/notification-preferences` | View or update optional email preferences |

#### Admin Portal & Internal Scheduler
| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/api/v1/admin/auth/login` | Admin sign-in (rejects customer accounts) |
| `POST` | `/api/v1/admin/auth/password/forgot` | Admin password reset request |
| `POST` | `/api/v1/admin/auth/password/reset` | Admin password reset confirmation |
| `GET`, `PATCH` | `/api/v1/admin/me` | View or update admin profile |
| `POST` | `/api/v1/admin/me/password` | Change admin password |
| `GET` | `/api/v1/admin/stats` | Total/verified/unverified users & confirmed salary totals |
| `GET` | `/api/v1/admin/users` | Search/filter users (`?payin_eligible=true`) |
| `GET` | `/api/v1/admin/users/{user_id}` | Full user inspection (KYC, salary account, wallets, beneficiaries, rules, runs) |
| `GET` | `/api/v1/admin/salary-transactions` | Platform-wide salary payments with search & filters |
| `GET` | `/api/v1/admin/salary-transactions/{payment_id}` | Inspect a single salary payment |
| `GET` | `/api/v1/admin/executions/{execution_id}` | Inspect any split execution & per-rule breakdown |
| `POST` | `/api/v1/admin/payin-runs/preview` | Preview eligible user's active split rules before test pay-in |
| `GET`, `POST` | `/api/v1/admin/payin-runs` | List or initiate sandbox salary pay-in via Paystack (`Idempotency-Key`) |
| `GET` | `/api/v1/admin/payin-runs/{run_id}` | Inspect admin pay-in run status & resulting split |
| `GET` | `/api/v1/admin/reconciliation-issues` | List reconciliation mismatches (`?unresolved=true`) |
| `POST` | `/api/v1/admin/reconciliation-issues/{issue_id}/resolve` | Mark a reconciliation issue resolved with note |
| `GET` | `/api/v1/admin/audit-logs` | Paginated append-only audit trail |
| `POST` | `/api/v1/internal/cron/tick` | Advisory-locked periodic runner (`X-Cron-Secret` header; optional `?reconcile=1`) |

</details>

---

## Tech Stack & Tool Choices

For full trade-offs and alternatives considered, see [`docs/TOOL_CHOICES.md`](docs/TOOL_CHOICES.md).

![How All PaySplit Tools Connect Together — 100% Free-Tier Real Sandbox Ecosystem](docs/tools-ecosystem.png)

| Layer | Choice | Why |
| --- | --- | --- |
| **Language & API** | Python 3.12 · Django 5.2 · DRF | Battle-tested ACID transactions, `select_for_update()`, declarative DB `CheckConstraint` & partial `UniqueConstraint`, zero-drift OpenAPI via `drf-spectacular`. |
| **Database** | PostgreSQL 16 (Neon / Docker) | Strict ACID locking, advisory locks (`pg_try_advisory_lock`), partial unique indexes. |
| **Authentication** | Django Auth + `simplejwt` | Stateless 15m JWTs + 7d rotating blacklisted refresh tokens for separate web/mobile/admin clients. |
| **Payments Sandbox** | Paystack (Test Mode) | Dedicated Virtual Accounts (`test-bank`), bank directory & NUBAN resolve, transfers, verification API, HMAC SHA-512 webhooks. |
| **KYC Sandbox** | Dojah (`sandbox.dojah.io`) | Nigeria BVN/NIN lookup, ML liveness, selfie matching, HMAC SHA-256 webhooks behind `VerificationProvider`. |
| **Transactional Email** | Brevo via `django-anymail` | 300 free real emails/day over HTTPS API (no blocked SMTP ports). |
| **PDFs & Encryption** | `reportlab` · `cryptography` (Fernet) | Pure-Python PDF receipts/statements; AES-128-CBC + HMAC-SHA256 PII field encryption. |
| **Hosting & Scheduler** | Render (Free) + `cron-job.org` | Free HTTPS Git deploys (`gunicorn` + `whitenoise`) + 5-min external cron tick. |
| **Observability** | `python-json-logger` · `sentry-sdk` | PII-redacted JSON logs with `X-Request-ID`, Sentry error tracking with PII disabled. |

---

## Local Setup & Running

### Prerequisites
- Python 3.12+
- PostgreSQL 16 (via Docker Compose, local Postgres, or Neon free tier)

### 1. Install dependencies & configure `.env`
```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
```

Generate a Fernet encryption key and paste it into `FIELD_ENCRYPTION_KEY` in `.env`:
```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Start PostgreSQL locally (skip if using Neon or an existing local Postgres instance):
```bash
docker compose up -d
```

### 2. Migrate, create an admin user & run the server
```bash
python manage.py migrate
python manage.py create_admin --email admin@paysplit.local --password "<ADMIN_PASSWORD>"
python manage.py runserver
```

Open **`http://localhost:8000/api/docs/`** for Swagger UI, **`http://localhost:8000/api/redoc/`** for ReDoc, or **`http://localhost:8000/ops-admin/`** for Django Admin.

### Environment Variables

See [`.env.example`](.env.example) and [`config/settings.py`](config/settings.py).

| Variable | Required? | Default / Example | Purpose |
| --- | --- | --- | --- |
| `DJANGO_SECRET_KEY` | **Yes** | *(none)* | Django cryptographic signing key |
| `DEBUG` | No | `False` (`True` locally) | Debug mode & relaxed local HTTPS cookie flags |
| `ALLOWED_HOSTS` | Production | `localhost,127.0.0.1` | Comma-separated hostnames (e.g. `.onrender.com`) |
| `CORS_ALLOWED_ORIGINS` | Optional | `""` | Comma-separated frontend origins |
| `CSRF_TRUSTED_ORIGINS` | Production admin | `""` | Comma-separated HTTPS origins for Django admin |
| `DATABASE_URL` | **Yes** | `postgresql://paysplit:paysplit@localhost:5432/paysplit` | PostgreSQL connection URL (Neon or local) |
| `FIELD_ENCRYPTION_KEY` | **Yes** | *(none)* | Fernet key for encrypting BVN/NIN & account numbers |
| `PAYSTACK_SECRET_KEY` | Payments | `sk_test_...` | Paystack test secret & webhook HMAC verification |
| `PAYSTACK_BASE_URL` | No | `https://api.paystack.co` | Paystack API base URL (no trailing slash) |
| `PAYSTACK_DVA_PREFERRED_BANK` | No | `test-bank` | Preferred DVA bank slug in test mode |
| `PAYSTACK_STARTER_SANDBOX_FALLBACK` | No | `True` | Test-mode (`sk_test_` only) fallback when Paystack Starter Business restricts DVA/transfers |
| `DOJAH_APP_ID` / `DOJAH_SECRET_KEY` | KYC | *(sandbox creds)* | Dojah App ID & Private Key (`test_sk_...`) |
| `DOJAH_BASE_URL` | No | `https://sandbox.dojah.io` | Dojah API base URL |
| `EMAIL_BACKEND` | No | `anymail.backends.brevo.EmailBackend` | Use `django.core.mail.backends.console.EmailBackend` locally without Brevo |
| `BREVO_API_KEY` | Brevo email | `xkeysib-...` | Brevo transactional API key |
| `DEFAULT_FROM_EMAIL` | Brevo email | `PaySplit <no-reply@example.com>` | Sender address verified in Brevo |
| `CRON_SECRET` | Cron endpoint | *(random secret)* | Expected `X-Cron-Secret` header for `/api/v1/internal/cron/tick` |
| `FRONTEND_URL` | No | `http://localhost:3000` | Base URL embedded in email verification/reset links |
| `ADMIN_URL` | No | `ops-admin/` | Mount path for Django Admin |
| `JWT_ACCESS_MINUTES` | No | `15` | JWT access token lifetime in minutes |
| `LOG_LEVEL` | No | `INFO` | Root JSON logger verbosity |
| `SENTRY_DSN` / `SENTRY_ENVIRONMENT` | Optional | `""` / `development` | Sentry error tracking (PII collection disabled) |

### Free Sandbox Configuration
- **Paystack (Test Mode):** Copy `sk_test_...` into `PAYSTACK_SECRET_KEY`. Under *Settings → Preferences → Transfers*, disable **Confirm transfers before sending (OTP)** so sandbox API payouts execute cleanly. Point Test Webhook URL to `https://<your-host>/api/v1/webhooks/paystack`.
- **Dojah (Sandbox):** Toggle the dashboard to **Sandbox**, go to *Developers → Configuration*, and copy **App ID** and **Private Key** (`test_sk_...`) into `DOJAH_APP_ID` and `DOJAH_SECRET_KEY`.
- **Brevo:** Copy your API v3 key into `BREVO_API_KEY` and set `DEFAULT_FROM_EMAIL` to a verified sender in Brevo.
- **cron-job.org:** Schedule a 5-minute `POST` to `https://<your-host>/api/v1/internal/cron/tick` with header `X-Cron-Secret: <CRON_SECRET>` (this runs missed-split recovery, webhook reprocessing, transfer retries/reconciliation, email retries, reminders, and monthly summaries — and keeps Render's free web service warm).

### Management Commands

| Command | Purpose |
| --- | --- |
| `python manage.py create_admin --email <email> --password <pw>` | Create or promote an admin user (`role=admin`, verified) |
| `python manage.py cron_tick [--reconcile]` | Run one idempotent cron tick locally (with optional provider reconciliation) |
| `python manage.py reconcile --days 2` | Reconcile local payments, transfers, and ledger invariants against Paystack |

---

## Deploying to Render (Free Tier)

This repo includes a Render Blueprint ([`render.yaml`](render.yaml)) and build script ([`build.sh`](build.sh)):
- **Build Command:** `./build.sh` (installs requirements, runs `collectstatic`, and runs `migrate`)
- **Start Command:** `gunicorn config.wsgi:application --workers 2 --timeout 60 --bind 0.0.0.0:$PORT`
- **Health Check Path:** `/health/live`
- Set `ALLOWED_HOSTS` to your Render hostname (e.g. `paysplit-api-k9xi.onrender.com,.onrender.com`), `DATABASE_URL` to your Neon Postgres URL, and fill in your sandbox keys in Render's **Environment** tab.
- Because Render's free tier has no interactive shell, run `create_admin` once locally pointed at your Neon `DATABASE_URL`.

---

## Testing & CI Verification

The automated test suite ([`tests/`](tests/)) runs **22 tests** covering financial invariants, edge cases, provider webhooks, and security boundaries:

| Test Module | Count | Coverage |
| --- | --- | --- |
| [`tests/test_engine.py`](tests/test_engine.py) | 10 | Pure split engine: fixed + percentage composition, priority/tie-break ordering, floor rounding, insufficient-funds skipping, remainder preservation, randomized property checks |
| [`tests/test_ledger.py`](tests/test_ledger.py) | 2 | Balanced journal enforcement, mixed-currency rejection, immutability, global debit/credit invariant |
| [`tests/test_auth_and_kyc.py`](tests/test_auth_and_kyc.py) | 3 | Registration/verification/login/logout, Dojah KYC flow + auto DVA provisioning, cross-user isolation & customer/admin RBAC |
| [`tests/test_splits_webhooks_transfers.py`](tests/test_splits_webhooks_transfers.py) | 3 | Signed Paystack webhooks, auto-split, outbound transfer settlement, idempotency, second credit in same cycle, manual `Run Now`, timeout reconciliation, failure release & Starter-sandbox fallback guard |
| [`tests/test_dashboard_statements_admin.py`](tests/test_dashboard_statements_admin.py) | 1 | Admin pay-in runs, dashboard accuracy, PDF receipts, CSV/PDF statements, `/health/ready`, and cron tick |
| [`tests/test_edge_cases.py`](tests/test_edge_cases.py) | 3 | Over-allocation & rule-deletion history preservation, idempotency conflict (`409`), provider reconciliation mismatch + admin resolve, PII-masked data export & zero-balance closure |

Run locally:
```bash
# Full test suite (SQLite fallback locally, or set TEST_DATABASE_URL for PostgreSQL 16)
pytest -v

# Validate OpenAPI schema with zero warnings
DJANGO_SETTINGS_MODULE=config.settings_test python manage.py spectacular --validate --fail-on-warn > /dev/null

# Django system checks
DJANGO_SETTINGS_MODULE=config.settings_test python manage.py check
```

GitHub Actions ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) automatically runs Django checks, OpenAPI validation, and the full `pytest` suite against **PostgreSQL 16** on every push and pull request to `main`.

---

## Known Limitations & Production Next Steps

- **Background workers:** On Render's free tier (no background worker dynos), retries, webhook recovery, reminders, and monthly summaries execute via the advisory-locked `/api/v1/internal/cron/tick` endpoint. In production, move transfer dispatch and email delivery to dedicated Celery/Dramatiq workers backed by Redis.
- **International KYC adapters:** `VerificationProvider` ([`apps/kyc/ports.py`](apps/kyc/ports.py)) and `apps/kyc/router.py` are structured for multi-region adapters (e.g., Didit, Stripe Identity, Persona); Nigeria (`NG` via Dojah) is the active adapter in v1.
- **Admin MFA:** Adding TOTP MFA (`django-otp`) for admin accounts is a recommended next hardening step for production.
