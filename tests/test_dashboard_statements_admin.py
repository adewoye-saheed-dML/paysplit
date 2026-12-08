"""Tests for dashboard, statements reconciliation, receipts, admin portal + test pay-in, health, and cron."""
import pytest
import responses
from django.conf import settings

from apps.ledger.services import get_user_salary_balance, get_wallet_balance, global_balance_check
from apps.splits.services import activate_or_resume_rule, create_split_rule
from apps.transactions.models import FinancialTransaction
from apps.wallets.services import create_wallet
from tests.conftest import auth_client, sign_paystack


@pytest.mark.django_db(transaction=True)
@responses.activate
def test_admin_payin_dashboard_receipts_statements_and_health(verified_user, unverified_user, admin_user, anon_client):
    wallet = create_wallet(user=verified_user, name="House Rent", category="rent", target_amount_minor=50_000_000)
    rule = create_split_rule(
        user=verified_user,
        name="Save 25%",
        destination_type="wallet",
        destination_id=wallet.id,
        method="percentage",
        fixed_amount_minor=None,
        percentage_bps=2500,
        priority=1,
    )
    activate_or_resume_rule(rule=rule)

    adm = auth_client(admin_user)
    # Unverified user is NOT selectable for admin pay-in (FR-30, FR-32)
    r_inel = adm.post(
        "/api/v1/admin/payin-runs",
        {"user_id": str(unverified_user.id), "amount_minor": 10_000_000},
        format="json",
        HTTP_IDEMPOTENCY_KEY="adm-inel-1",
    )
    assert r_inel.status_code == 400
    assert r_inel.json()["error"]["code"] == "user_not_payin_eligible"

    # Admin preview + initiate pay-in for verified user
    assert adm.get(f"/api/v1/admin/payin-runs/preview?user_id={verified_user.id}").status_code == 200
    responses.add(
        responses.POST,
        f"{settings.PAYSTACK_BASE_URL}/transaction/initialize",
        json={"status": True, "data": {"authorization_url": "https://checkout.paystack.com/test", "reference": "ADMPAY_REF_1"}},
        status=200,
    )
    r_init = adm.post(
        "/api/v1/admin/payin-runs",
        {"user_id": str(verified_user.id), "amount_minor": 40_000_000},
        format="json",
        HTTP_IDEMPOTENCY_KEY="adm-pay-1",
    )
    assert r_init.status_code == 201
    run_id = r_init.json()["id"]
    assert r_init.json()["status"] == "awaiting_payment"  # Does NOT imply success before webhook!

    # Paystack webhook confirms admin pay-in -> triggers normal split logic
    wh = {
        "event": "charge.success",
        "data": {
            "id": 8881,
            "reference": "ADMPAY_REF_1",
            "amount": 40_000_000,
            "fees": 0,
            "channel": "card",
            "status": "success",
            "domain": "test",
            "customer": {"customer_code": "CUS_test_chidi"},
            "metadata": {"kind": "salary_payin", "user_id": str(verified_user.id), "admin_run_id": run_id},
        },
    }
    responses.add(responses.GET, f"{settings.PAYSTACK_BASE_URL}/transaction/verify/ADMPAY_REF_1", json={"status": True, "data": wh["data"]}, status=200)
    b, sig = sign_paystack(wh)
    assert anon_client.post("/api/v1/webhooks/paystack", data=b, content_type="application/json", HTTP_X_PAYSTACK_SIGNATURE=sig).status_code == 200

    # Admin inspects completed run
    r_run_det = adm.get(f"/api/v1/admin/payin-runs/{run_id}")
    assert r_run_det.status_code == 200
    assert r_run_det.json()["status"] == "split_completed"
    assert r_run_det.json()["split_execution"]["total_wallets_minor"] == 10_000_000
    assert r_run_det.json()["split_execution"]["remaining_minor"] == 30_000_000

    # Admin stats reflect confirmed salary and separate test vs live
    r_stats = adm.get("/api/v1/admin/stats")
    assert r_stats.status_code == 200
    assert r_stats.json()["total_confirmed_salary_minor"] == 40_000_000
    assert r_stats.json()["salary_breakdown_minor"]["test"] == 40_000_000

    # Customer Dashboard does NOT double-count internal wallet allocation as new income (FR-21)
    cust = auth_client(verified_user)
    r_dash = cust.get("/api/v1/dashboard")
    assert r_dash.status_code == 200
    dash = r_dash.json()
    assert dash["salary_received_minor"] == 40_000_000
    assert dash["allocated_to_wallets_minor"] == 10_000_000
    assert dash["total_wallet_balance_minor"] == 10_000_000
    assert dash["remaining_salary_minor"] == 30_000_000

    # Transaction receipt (JSON + PDF)
    txn = FinancialTransaction.objects.filter(user=verified_user, type="wallet_allocation").first()
    assert cust.get(f"/api/v1/transactions/{txn.reference}/receipt?format=json").status_code == 200
    r_pdf = cust.get(f"/api/v1/transactions/{txn.reference}/receipt?format=pdf")
    assert r_pdf.status_code == 200 and r_pdf["Content-Type"] == "application/pdf"
    assert r_pdf.content.startswith(b"%PDF")

    # Reconciled statements (JSON, CSV, PDF)
    r_stmt = cust.get("/api/v1/statements?format=json")
    assert r_stmt.status_code == 200
    stmt = r_stmt.json()
    assert stmt["reconciled"] is True
    assert stmt["opening_balance_minor"] + stmt["total_inflows_minor"] - stmt["total_outflows_minor"] == stmt["closing_balance_minor"]
    assert stmt["closing_balance_minor"] == get_user_salary_balance(verified_user) + get_wallet_balance(wallet)

    r_csv = cust.get("/api/v1/statements?format=csv")
    assert r_csv.status_code == 200 and "text/csv" in r_csv["Content-Type"]
    r_spdf = cust.get("/api/v1/statements?format=pdf")
    assert r_spdf.status_code == 200 and r_spdf.content.startswith(b"%PDF")

    # Health & Cron endpoints
    assert anon_client.get("/health/live").status_code == 200
    r_ready = anon_client.get("/health/ready")
    assert r_ready.status_code == 200
    assert r_ready.json()["checks"]["ledger_balanced"] == "ok"
    assert global_balance_check() is True

    assert anon_client.post("/api/v1/internal/cron/tick").status_code == 403
    assert anon_client.post("/api/v1/internal/cron/tick", HTTP_X_CRON_SECRET=settings.CRON_SECRET).status_code == 200
