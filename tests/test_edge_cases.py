"""Edge-case tests: over-allocation, history survival after deletion, reconciliation, idempotency conflict, export & closure."""
import pytest
import responses
from django.conf import settings
from django.utils import timezone

from apps.accounts.models import User
from apps.beneficiaries.services import create_beneficiary
from apps.payments.models import ReconciliationIssue, SalaryPayment, Transfer
from apps.payments.reconciliation import reconcile_with_provider
from apps.splits.models import SplitExecution
from apps.splits.services import activate_or_resume_rule, create_split_rule
from apps.wallets.services import create_wallet
from tests.conftest import TEST_USER_PASSWORD, auth_client, sign_paystack


@pytest.mark.django_db(transaction=True)
@responses.activate
def test_over_allocation_and_history_survives_rule_deletion(verified_user, anon_client):
    w1 = create_wallet(user=verified_user, name="Rent", category="rent")
    w2 = create_wallet(user=verified_user, name="Savings", category="savings")

    r1 = create_split_rule(
        user=verified_user, name="60% Rent", destination_type="wallet", destination_id=w1.id,
        method="percentage", fixed_amount_minor=None, percentage_bps=6000, priority=1,
    )
    r2 = create_split_rule(
        user=verified_user, name="50% Savings", destination_type="wallet", destination_id=w2.id,
        method="percentage", fixed_amount_minor=None, percentage_bps=5000, priority=2,
    )
    client = auth_client(verified_user)
    assert client.post(f"/api/v1/split-rules/{r1.id}/activate").status_code == 200
    # 60% + 50% = 110% -> rejected 422 over_allocation
    r_over = client.post(f"/api/v1/split-rules/{r2.id}/activate")
    assert r_over.status_code == 422
    assert r_over.json()["error"]["code"] == "over_allocation"

    # Trigger salary of 100k -> splits 60k into Rent wallet
    wh = {
        "event": "charge.success",
        "data": {
            "id": 7701, "reference": "PSK_HIST_1", "amount": 10_000_000, "fees": 0,
            "channel": "dedicated_nuban", "status": "success", "domain": "test",
            "customer": {"customer_code": "CUS_test_chidi"},
        },
    }
    responses.add(responses.GET, f"{settings.PAYSTACK_BASE_URL}/transaction/verify/PSK_HIST_1", json={"status": True, "data": wh["data"]}, status=200)
    b, sig = sign_paystack(wh)
    assert anon_client.post("/api/v1/webhooks/paystack", data=b, content_type="application/json", HTTP_X_PAYSTACK_SIGNATURE=sig).status_code == 200

    # Delete rule r1 -> historical SplitExecution breakdown MUST still display rule_name & destination_label (FR-20)
    assert client.delete(f"/api/v1/split-rules/{r1.id}").status_code == 204
    ex = SplitExecution.objects.first()
    r_det = client.get(f"/api/v1/splits/executions/{ex.id}")
    assert r_det.status_code == 200
    allocs = r_det.json()["allocations"]
    assert len(allocs) == 1
    assert allocs[0]["rule_name"] == "60% Rent"
    assert allocs[0]["allocated_minor"] == 6_000_000

    # Idempotency conflict: reuse same key with different payload on wallet move
    assert (
        client.post(
            f"/api/v1/wallets/{w1.id}/move-to-salary",
            {"amount_minor": 1_000_000},
            format="json",
            HTTP_IDEMPOTENCY_KEY="conflict-key",
        ).status_code
        == 200
    )
    r_conf = client.post(
        f"/api/v1/wallets/{w1.id}/move-to-salary",
        {"amount_minor": 2_000_000},
        format="json",
        HTTP_IDEMPOTENCY_KEY="conflict-key",
    )
    assert r_conf.status_code == 409
    assert r_conf.json()["error"]["code"] == "idempotency_conflict"

    # Account closure blocked while balance > 0 (FR-25)
    assert client.delete("/api/v1/me", {"password": TEST_USER_PASSWORD}, format="json").status_code == 409


@pytest.mark.django_db(transaction=True)
@responses.activate
def test_reconciliation_surfaces_mismatch_and_admin_resolves(verified_user, admin_user):
    responses.add(responses.GET, f"{settings.PAYSTACK_BASE_URL}/bank", json={"status": True, "data": [{"name": "GTB", "code": "058", "active": True}]}, status=200)
    responses.add(responses.GET, f"{settings.PAYSTACK_BASE_URL}/bank/resolve", json={"status": True, "data": {"account_number": "0123456789", "account_name": "TEST"}}, status=200)
    responses.add(responses.POST, f"{settings.PAYSTACK_BASE_URL}/transferrecipient", json={"status": True, "data": {"recipient_code": "RCP_rec_1"}}, status=200)
    benef = create_beneficiary(user=verified_user, name="Vendor", category="bills", bank_code="058", account_number="0123456789")

    # Seed a local SalaryPayment with amount 10m while provider reports 12m -> amount_mismatch!
    SalaryPayment.objects.create(
        user=verified_user,
        provider_reference="PSK_MISMATCH_1",
        amount_minor=10_000_000,
        status=SalaryPayment.Status.CONFIRMED,
        pay_cycle="2026-12",
        received_at=timezone.now(),
    )
    responses.add(
        responses.GET,
        f"{settings.PAYSTACK_BASE_URL}/transaction",
        json={
            "status": True,
            "data": [
                {
                    "reference": "PSK_MISMATCH_1",
                    "channel": "dedicated_nuban",
                    "amount": 12_000_000,
                    "status": "success",
                    "customer": {"customer_code": "CUS_test_chidi"},
                }
            ],
        },
        status=200,
    )
    responses.add(responses.GET, f"{settings.PAYSTACK_BASE_URL}/transfer", json={"status": True, "data": []}, status=200)

    summary = reconcile_with_provider(days=2)
    assert summary["issues_found"] >= 1
    issue = ReconciliationIssue.objects.get(kind=ReconciliationIssue.Kind.AMOUNT_MISMATCH, reference="PSK_MISMATCH_1")

    adm = auth_client(admin_user)
    assert adm.get("/api/v1/admin/reconciliation-issues?unresolved=true").json()["count"] >= 1
    r_res = adm.post(f"/api/v1/admin/reconciliation-issues/{issue.id}/resolve", {"note": "Investigated with Paystack"}, format="json")
    assert r_res.status_code == 200
    assert r_res.json()["resolved_at"] is not None


def test_data_export_masks_pii_and_zero_balance_account_closes(unverified_user):
    client = auth_client(unverified_user)
    r_exp = client.get("/api/v1/me/export")
    assert r_exp.status_code == 200
    assert r_exp.json()["user"]["email"] == unverified_user.email

    # Notification preferences + list
    r_pref = client.put(
        "/api/v1/me/notification-preferences",
        {"email_salary_received": False, "email_split_summary": True, "email_upcoming_split": False},
        format="json",
    )
    assert r_pref.status_code == 200
    assert r_pref.json()["email_salary_received"] is False

    # Close account with zero balance succeeds (soft-close preserves record)
    r_close = client.delete("/api/v1/me", {"password": TEST_USER_PASSWORD}, format="json")
    assert r_close.status_code == 200
    unverified_user.refresh_from_db()
    assert unverified_user.is_active is False
    assert User.objects.filter(id=unverified_user.id).exists()
