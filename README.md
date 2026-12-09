# PaySplit Backend API

PaySplit is a fintech salary-splitting backend API built with **Django 5.2**, **Django REST Framework**, **PostgreSQL**, **Paystack (test mode)**, **Dojah (sandbox)**, and **Brevo**.

Salaried users verify their identity, receive a dedicated Paystack Virtual Collection Account (DVA), configure purpose-based **Wallets**, external **Beneficiaries**, and prioritized **Split Rules**, and have confirmed incoming salaries automatically split with a strict double-entry ledger, idempotency, reconciliation, receipts/statements, notifications, and an admin portal API.

> **Live URL:** `<add your deployed Render URL here>`  
> **Interactive Swagger UI:** `<live-url>/api/docs/`  
> **ReDoc:** `<live-url>/api/redoc/`  
> **OpenAPI 3 Spec:** [`openapi.yaml`](openapi.yaml)  
> **Demo Video:** `<add your 3–5 min demo link here>`  
> **Tool-Choice Writeup:** [`docs/TOOL_CHOICES.md`](docs/TOOL_CHOICES.md)

---

## Architecture Overview

PaySplit uses a **provider-agnostic Ports & Adapters architecture**. Core financial domains (`ledger`, `splits`, `transactions`, `wallets`) never import Paystack or Dojah SDKs/clients directly.

```
Clients (Web / Mobile / Admin)
        │
        ▼
  DRF REST API (/api/v1/) + JWT Auth + RBAC + Rate Limiting + Audit Log
        │
        ├──► accounts / kyc ──► VerificationProvider Port ──► Regional Router ──► DojahProvider (NG)
        ├──► wallets / beneficiaries / splits (pure plan_split engine)
        ├──► ledger (immutable double-entry JournalEntry / JournalLine)
        ├──► transactions (dashboard, search, PDF receipts, reconciled CSV/PDF statements)
        ├──► notifications (deduplicated in-app + Brevo email outbox)
        └──► payments ──► PaymentProvider Port ──► PaystackProvider (DVA, Transfers, Webhooks, Reconciliation)
```

### Core Engineering Guarantees

1. **Integer Minor Units Only (`apps/core/money.py`):** All money is stored as `BigIntegerField` in kobo (`amount_minor`) with explicit `currency`. Percentages use basis points (`1000` = `10%`) with **floor rounding**, so rounding can never over-allocate funds.
2. **Immutable Double-Entry Ledger (`apps/ledger`):** Every money movement posts a balanced `JournalEntry` (`SUM(debits) == SUM(credits)`). Account and wallet balances are always derived from `JournalLine` sums, never mutated in place. Reversals/failures post compensating entries.
   - `Salary received`: Debit `PAYSTACK_CASH` (+ `PROVIDER_FEES`), Credit `USER_SALARY`
   - `Wallet allocation`: Debit `USER_SALARY`, Credit `USER_WALLET`
   - `Beneficiary transfer reserved`: Debit `USER_SALARY`, Credit `TRANSFERS_IN_FLIGHT`
   - `Transfer settled`: Debit `TRANSFERS_IN_FLIGHT`, Credit `PAYSTACK_CASH`
   - `Transfer failed / reversed`: Debit `TRANSFERS_IN_FLIGHT` (or `PAYSTACK_CASH`), Credit `USER_SALARY`
   - `Wallet → Salary Account`: Debit `USER_WALLET`, Credit `USER_SALARY`
3. **Deterministic Split Engine (`apps/splits/engine.py`):**
   - Pure Python module with zero DB/provider imports.
   - Max **one split rule per Wallet or Beneficiary** enforced at DB level via partial `UniqueConstraint`.
   - Priority `1` (highest) to `10` (lowest); equal priorities tie-break by `created_at`.
   - Percentage rules always calculate from the **original confirmed salary** (never the post-rule remainder).
   - **Insufficient funds:** skips the whole rule (never partially fulfilled), records `requested_minor` and `available_before_minor`, and continues evaluating lower-priority rules.
   - **Remainder:** always stays in the user's salary collection account.
4. **Idempotency & Concurrency:**
   - Inbound Paystack webhooks verified via HMAC SHA-512 (`x-paystack-signature`) and deduplicated in `WebhookEvent`.
   - Confirmed payments verified back against Paystack (`GET /transaction/verify/:reference`) before ledger posting.
   - `select_for_update()` row locks on `LedgerAccount` and `SalaryPayment` prevent double-allocation under concurrent calls.
   - Partial unique constraint `one_auto_execution_per_cycle` prevents duplicate automatic splits in the same pay cycle.
   - Every outbound beneficiary transfer uses a deterministic reference (`ps-<exec>-<rule>`) reused across retries; timeouts enter `unknown` and are reconciled via `GET /transfer/verify/:reference` before retrying.
   - Money-moving POSTs (`run-now`, `move-to-salary`, `admin/payin-runs`) require an `Idempotency-Key` header.
5. **Backend KYC Gating & Tiered Limits:** Unverified users may configure wallets, beneficiaries, and draft rules, but backend service guards (`apps/core/eligibility.py`) block activation, execution, transfers, and wallet-to-salary moves until KYC is `approved` and the salary account is `active`.
6. **Wallets as Ledger Sub-Accounts:** Because Paystack does not expose separate sub-wallet accounts, Wallets are modeled as ledger sub-accounts backed by funds held in Paystack. This makes internal allocations instant and fully supports `FR-11` (Wallet → Salary Account).

---

## Local Setup

### Prerequisites
- Python 3.12+
- PostgreSQL 16 (via Docker Compose or Neon free tier)

### 1. Clone, configure, and install
```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
```
Generate a Fernet encryption key and update `.env`:
```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```
Start PostgreSQL locally (optional if using Neon):
```bash
docker compose up -d
```

### 2. Migrate, create an admin, and run
```bash
python manage.py migrate
python manage.py create_admin --email admin@paysplit.local --password "<ADMIN_PASSWORD>"
python manage.py runserver
```

### 3. Sandbox Setup (Free Accounts)
- **Paystack (Test Mode):** Copy `sk_test_...` into `PAYSTACK_SECRET_KEY`. Under *Settings → Preferences → Transfers*, disable **Confirm transfers before sending (OTP)** so sandbox API transfers process cleanly. Point Test Webhook URL to `https://<your-tunnel-or-render>/api/v1/webhooks/paystack`.
- **Dojah (Sandbox):** Copy App ID and sandbox secret key into `DOJAH_APP_ID` / `DOJAH_SECRET_KEY` (`DOJAH_BASE_URL=https://sandbox.dojah.io`).
- **Brevo:** Copy API key into `BREVO_API_KEY` and verify `DEFAULT_FROM_EMAIL` (or set `EMAIL_BACKEND=django.core.mail.backends.console.EmailBackend` for local dev).
- **cron-job.org (Scheduler):** Schedule a free 5-minute POST to `https://<your-app>/api/v1/internal/cron/tick` with header `X-Cron-Secret: <CRON_SECRET>`. Locally, run `python manage.py cron_tick`.

---

## Running Tests & Verification

```bash
# Run full suite (uses SQLite fallback locally, or set TEST_DATABASE_URL for Postgres 16)
pytest -v

# Run reconciliation manually
python manage.py reconcile --days 2

# Regenerate / validate OpenAPI spec
DJANGO_SETTINGS_MODULE=config.settings_test python manage.py spectacular --validate --fail-on-warn
```

---

## API Conventions & Exercising the API

- **Base URL:** `/api/v1/`
- **Authentication:** `Authorization: Bearer <access_token>` (15-min access, 7-day rotating blacklisted refresh)
- **Error Envelope:** `{"error": {"code": "...", "message": "...", "details": {...}}}`
- **Interactive Docs:** `/api/docs/` (Swagger UI) and `/api/redoc/`
- **Postman Collection:** Import [`postman/PaySplit.postman_collection.json`](postman/PaySplit.postman_collection.json)
- **cURL Walkthrough:** See [`docs/curl-examples.md`](docs/curl-examples.md)
- **Health Endpoints:** `GET /health/live` and `GET /health/ready` (verifies DB connectivity and global ledger invariant `SUM(debits) == SUM(credits)`)

---

## Known Limitations & Production Next Steps
- **Async workers:** On Render's free tier (no background worker dynos), periodic recovery/retries run via an advisory-locked `/internal/cron/tick` endpoint. In production, move transfer dispatch and email delivery to Celery/Dramatiq workers backed by Redis.
- **International KYC:** The `VerificationProvider` port and regional router (`apps/kyc/router.py`) are ready for international adapters (e.g., Stripe Identity / Didit) with zero changes to core split/ledger logic.
- **MFA:** Adding TOTP MFA (`django-otp`) for admin accounts is a straightforward next hardening step.
