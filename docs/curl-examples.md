# PaySplit API — cURL Examples

Set your base URL first:
```bash
export BASE="http://localhost:8000"
```

## 1. Health Checks
```bash
curl -s "$BASE/health/live"
curl -s "$BASE/health/ready"
```

## 2. Register, Verify Email & Login
```bash
# Register
curl -s -X POST "$BASE/api/v1/auth/register" \
  -H "Content-Type: application/json" \
  -d '{
    "first_name": "Chidi",
    "last_name": "Eze",
    "email": "chidi@example.com",
    "password": "StrongPassword123!",
    "confirm_password": "StrongPassword123!"
  }'

# Verify email (grab token from verification email)
curl -s -X POST "$BASE/api/v1/auth/verify-email" \
  -H "Content-Type: application/json" \
  -d '{"token": "<VERIFY_TOKEN>"}'

# Sign in and store access token
export TOKEN=$(curl -s -X POST "$BASE/api/v1/auth/login" \
  -H "Content-Type: application/json" \
  -d '{"email": "chidi@example.com", "password": "StrongPassword123!"}' \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['access'])")
```

## 3. Profile, Expected Salary Date & Onboarding Status
```bash
curl -s -X PUT "$BASE/api/v1/me/profile" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"country": "NG", "phone": "08012345678"}'

curl -s -X PUT "$BASE/api/v1/me/salary-date" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"expected_salary_day": 25}'

curl -s "$BASE/api/v1/me/onboarding" -H "Authorization: Bearer $TOKEN"
```

## 4. Regional KYC (Nigeria BVN/NIN + Liveness) & Salary Account
```bash
# Check regional KYC config
curl -s "$BASE/api/v1/kyc/config" -H "Authorization: Bearer $TOKEN"

# Submit BVN or NIN (Dojah sandbox test BVN: 22222222222)
curl -s -X POST "$BASE/api/v1/kyc/identity" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"id_type": "BVN", "id_number": "22222222222"}'

# Submit liveness selfie (base64 JPEG)
curl -s -X POST "$BASE/api/v1/kyc/liveness" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"selfie_image": "<BASE64_SELFIE>"}'

# Check dedicated virtual salary account (auto-provisioned on KYC approval)
curl -s "$BASE/api/v1/salary-account" -H "Authorization: Bearer $TOKEN"
```

## 5. Wallets, Beneficiaries & Split Rules
```bash
# Create a Savings Wallet (target ₦500,000 = 50,000,000 kobo)
curl -s -X POST "$BASE/api/v1/wallets" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name": "Savings", "category": "savings", "target_amount_minor": 50000000}'

# List banks & resolve an account
curl -s "$BASE/api/v1/banks" -H "Authorization: Bearer $TOKEN"
curl -s -X POST "$BASE/api/v1/banks/resolve" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"bank_code": "058", "account_number": "0123456789"}'

# Add a Beneficiary
curl -s -X POST "$BASE/api/v1/beneficiaries" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Mother",
    "category": "family",
    "bank_code": "058",
    "account_number": "0123456789",
    "narration": "Monthly upkeep"
  }'

# Create Split Rules (fixed ₦200,000 = 20,000,000 kobo; 10% = 1000 bps)
curl -s -X POST "$BASE/api/v1/split-rules" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "10% Family Support",
    "destination_type": "beneficiary",
    "destination_id": "<BENEFICIARY_ID>",
    "method": "percentage",
    "percentage_bps": 1000,
    "priority": 1
  }'

# Activate Split Rule (requires approved KYC + active salary account)
curl -s -X POST "$BASE/api/v1/split-rules/<RULE_ID>/activate" \
  -H "Authorization: Bearer $TOKEN"
```

## 6. Splits, Manual Run Now, Wallet Move, Dashboard, Receipts & Statements
```bash
# Preview & trigger manual Run Now (if unallocated confirmed salary exists)
curl -s "$BASE/api/v1/splits/preview" -H "Authorization: Bearer $TOKEN"
curl -s -X POST "$BASE/api/v1/splits/run-now" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Idempotency-Key: run-2026-12-01"

# View split execution history & breakdown
curl -s "$BASE/api/v1/splits/executions" -H "Authorization: Bearer $TOKEN"

# Move money from Wallet back to Salary Account (₦50,000 = 5,000,000 kobo)
curl -s -X POST "$BASE/api/v1/wallets/<WALLET_ID>/move-to-salary" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: w2s-001" \
  -d '{"amount_minor": 5000000}'

# Dashboard, Transactions, Receipt PDF, CSV/PDF Statements
curl -s "$BASE/api/v1/dashboard" -H "Authorization: Bearer $TOKEN"
curl -s "$BASE/api/v1/transactions?type=wallet_allocation" -H "Authorization: Bearer $TOKEN"
curl -s -o receipt.pdf "$BASE/api/v1/transactions/<TXN_REF>/receipt?format=pdf" -H "Authorization: Bearer $TOKEN"
curl -s -o statement.csv "$BASE/api/v1/statements?format=csv" -H "Authorization: Bearer $TOKEN"
curl -s -o statement.pdf "$BASE/api/v1/statements?format=pdf" -H "Authorization: Bearer $TOKEN"
```

## 7. Admin Portal & Test Salary Pay-in
```bash
export ADMIN_TOKEN=$(curl -s -X POST "$BASE/api/v1/admin/auth/login" \
  -H "Content-Type: application/json" \
  -d '{"email": "admin@paysplit.local", "password": "ChangeMe123!"}' \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['access'])")

curl -s "$BASE/api/v1/admin/stats" -H "Authorization: Bearer $ADMIN_TOKEN"
curl -s "$BASE/api/v1/admin/users?payin_eligible=true" -H "Authorization: Bearer $ADMIN_TOKEN"

# Initiate a ₦600,000 (60,000,000 kobo) sandbox salary pay-in
curl -s -X POST "$BASE/api/v1/admin/payin-runs" \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: adm-payin-001" \
  -d '{"user_id": "<USER_ID>", "amount_minor": 60000000}'
```
