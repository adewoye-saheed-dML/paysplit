# PaySplit — Tool & Architecture Choices Writeup

This document explains every language, framework, database, sandbox provider, and platform chosen for the PaySplit backend, the alternatives considered, and the trade-offs accepted under the 3-day free-tier constraints.

---

## 1. Language & Framework: Python 3.12 + Django 5.2 LTS + Django REST Framework

- **Why:** Financial backends live or die on transactional correctness, strict validation, and maintainability. Django provides battle-tested `transaction.atomic()` + `select_for_update()` row locking, declarative database `CheckConstraint` and partial `UniqueConstraint` support, first-party authentication with password validators, and mature ORM migrations. DRF pairs cleanly with `drf-spectacular` to generate a zero-drift OpenAPI 3 specification directly from serializers and views.
- **Alternatives considered:**
  - *FastAPI + SQLAlchemy:* Faster raw throughput and native async, but requires assembling auth, migrations, rate limiting, and admin tooling manually — higher boilerplate risk within a 3-day timebox.
  - *NestJS + Prisma (TypeScript):* Great type safety, but Prisma's support for partial unique indexes and raw `SELECT ... FOR UPDATE` locks is clunkier than Django ORM.
- **Trade-off:** Synchronous WSGI workers (Gunicorn) mean outbound provider calls (Paystack/Dojah) occupy a worker during the HTTP timeout window; mitigated with strict `(5s, 25s)` timeouts and moving provider dispatch after `transaction.on_commit()`.

## 2. Database: PostgreSQL 16 (Neon Free Tier)

- **Why:** Double-entry accounting and concurrent split execution require strict ACID transactions, row-level locks (`SELECT ... FOR UPDATE`), `pg_try_advisory_lock`, `CHECK` constraints (positive amounts, single-sided journal lines), and **partial unique indexes** (one active/draft/paused rule per destination; one automatic split execution per `(user, pay_cycle)`). Neon provides free serverless PostgreSQL 16 with SSL enabled by default.
- **Alternatives considered:** Supabase Postgres (also great; Neon's cold-start branching and clean connection URL are minimal overhead), SQLite (unacceptable for production concurrency and row locks, used only as a fast local fallback when Postgres isn't running locally; CI runs full tests on PostgreSQL 16).
- **Trade-off:** Neon's free tier scales to zero after inactivity (~500ms wake-up on the first query); kept warm via the 5-minute cron tick.

## 3. Authentication: First-Party Django Auth + `djangorestframework-simplejwt`

- **Why:** Separate web and mobile clients consume this API, making stateless JWT access tokens (15-minute lifetime) + rotating, blacklisted refresh tokens (7-day lifetime) ideal. First-party Django auth integrates directly with our custom `User` model (`role = customer | admin`), email verification via SHA-256-hashed one-time tokens, and full refresh-token revocation on password reset — paired with real transactional email delivery via Brevo.
- **Alternatives considered:** Auth0 / Clerk (adds external vendor lock-in and user-sync complexity for separate admin vs. customer RBAC and custom email verification states).
- **Trade-off:** Revoking an *access* token before its 15-minute expiry requires short TTLs rather than per-request session lookup; mitigated by the 15-minute access TTL and immediate refresh-token blacklisting.

## 4. Payments Sandbox: Paystack (Test Mode)

- **Why:** Paystack is the leading Nigerian payment rail and covers every payment capability PaySplit needs in one free sandbox: Dedicated Virtual Accounts (`POST /dedicated_account` with `test-bank`), bank directory & NUBAN account resolution (`GET /bank`, `GET /bank/resolve`), transfer recipients & payouts (`POST /transferrecipient`, `POST /transfer`, `GET /transfer/verify/:ref`), payment verification (`GET /transaction/verify/:ref`), and HMAC SHA-512 signed webhooks.
- **Alternatives considered:** Flutterwave (comparable capabilities, slightly noisier test DVA behavior), Stripe (doesn't support NGN NUBAN bank accounts/transfers).
- **Trade-offs & Design Decisions:**
  - *Wallets as ledger sub-accounts:* Paystack does not provide per-purpose sub-wallets, so Wallets are represented as internal ledger accounts (`USER_WALLET:<id>`) backed by Paystack funds. This makes wallet allocations atomic and enables `FR-11` (Wallet → Salary Account).
  - *Admin test pay-ins:* Paystack does not expose a direct API to credit a test DVA programmatically. Our adapter supports both Paystack's demo bank transfer directly to the DVA and an API-initialized test checkout (`POST /transaction/initialize`) tagged with metadata — both exercise the exact same signed `charge.success` webhook and verification flow (`FR-32`).
  - *Paystack Starter Business DVA & transfer restriction:* Paystack restricts `POST /dedicated_account` ("Dedicated NUBAN is not available for your business") and `POST /transfer` ("You cannot initiate third party payouts as a starter business") to CAC-registered businesses even in test mode. When running with an `sk_test_...` key (`PAYSTACK_STARTER_SANDBOX_FALLBACK=True`), `PaystackProvider` calls real Paystack first (creating the real `CUS_...` customer, verifying banks/NUBANs, creating real recipients, initializing real Checkout pay-ins, verifying transactions, and validating HMAC webhooks) and only falls back to a deterministic test-mode virtual account / transfer settlement if Paystack returns its explicit Starter-Business tier restriction. This fallback is strictly disabled for `sk_live_...` keys.

## 5. Identity Verification (KYC) Sandbox: Dojah

- **Why:** Suggested in the brief and purpose-built for Nigeria: provides BVN lookup, NIN lookup, ML liveness detection, and selfie-to-ID photo matching in a free sandbox (`sandbox.dojah.io`). Isolated behind `VerificationProvider` (`apps/kyc/ports.py`) and routed by country (`apps/kyc/router.py`), so international adapters (e.g., Didit, Stripe Identity, Persona) can be plugged in without touching core business logic.
- **Alternatives considered:** Smile ID, Prembly (both viable; Dojah's REST sandbox is fast to provision with minimal approval friction).
- **Trade-off:** Sandbox endpoints use synthetic test IDs; we encrypt stored BVN/NIN values with Fernet (`cryptography`), store only `last4` in plaintext, and never persist raw selfie photos or full provider PII payloads.

## 6. Transactional Email: Brevo (Free Tier) via `django-anymail`

- **Why:** Brevo's free tier offers 300 real transactional emails/day via HTTPS API (avoiding SMTP port blocks on free cloud hosts) and works seamlessly through `django-anymail`. Switching providers later (Resend, Postmark, SendGrid) is a two-line settings change.
- **Alternatives considered:** Mailtrap (testing inbox only), Resend (requires verified custom domain for non-owner recipients).
- **Trade-off:** Emails are sent via an outbox pattern stored on `Notification` rows so failed deliveries are automatically retried on the cron tick without failing financial transactions.

## 7. Hosting & Scheduling: Render (Free Web Service) + cron-job.org

- **Why:** Render deploys directly from Git with free HTTPS and zero-config Gunicorn + WhiteNoise static serving (for Swagger UI). Because Render's free tier does not include background worker or cron dynos, we expose a secret-protected (`X-Cron-Secret`) idempotent `/api/v1/internal/cron/tick` endpoint guarded by a PostgreSQL advisory lock and invoked every 5 minutes by `cron-job.org` (free).
- **What the cron tick handles:** missed automatic splits, reprocessing failed webhooks, dispatching queued/due transfer retries, reconciling `pending`/`unknown` transfers with Paystack, retrying failed emails, upcoming expected-salary reminders, and monthly split summaries.
- **Alternatives considered:** Railway (trial credit expires), Celery + Redis (requires paid worker dyno on Render).
- **Trade-off:** 5-minute polling granularity for retries/reminders vs. sub-second queue workers; completely acceptable for async bank transfers and daily reminders while keeping infrastructure 100% free.

## 8. PDF Generation, Observability, Encryption & Testing

- **PDFs (`reportlab`):** Pure Python with zero native OS dependencies (unlike WeasyPrint/Cairo/Pango), ensuring reliable builds on Render free containers.
- **OpenAPI (`drf-spectacular`):** Generates a warning-free OpenAPI 3.0.3 schema (`openapi.yaml`), Swagger UI, and ReDoc directly from code.
- **Observability (`python-json-logger` + `sentry-sdk`):** Structured JSON logs with per-request `X-Request-ID` correlation, automatic PII/secret redaction filter, Sentry error tracking (`send_default_pii=False`), and `/health/live` + `/health/ready` (checking DB + global ledger balance invariant).
- **Encryption (`cryptography.fernet`):** Authenticated symmetric encryption (AES-128-CBC + HMAC-SHA256) for BVN/NIN and beneficiary NUBAN numbers at rest.
- **Testing (`pytest-django` + `responses` + GitHub Actions):** Fast unit tests for the pure split engine (including randomized property tests), double-entry ledger invariants, idempotency, webhook verification, timeout/failure transfer reconciliation, KYC gating, and RBAC — executed automatically against PostgreSQL 16 in CI.
