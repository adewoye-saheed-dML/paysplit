"""End-to-end tests for webhooks, auto-splits, Run Now, idempotency, transfers, timeouts, and Wallet->Salary."""
from datetime import timedelta

import pytest
import requests
import responses
from django.conf import settings
from django.utils import timezone

from apps.beneficiaries.services import create_beneficiary
from apps.ledger.services import get_user_salary_balance, get_wallet_balance, global_balance_check
from apps.payments.models import SalaryPayment, Transfer
from apps.payments.services import dispatch_transfer, reconcile_pending_transfers
from apps.splits.models import SplitExecution
from apps.splits.services import activate_or_resume_rule, create_split_rule
from apps.wallets.services import create_wallet
from tests.conftest import auth_client, sign_paystack


def _mock_beneficiary_paystack():
    responses.add(
        responses.GET,
        f"{settings.PAYSTACK_BASE_URL}/bank",
        json={"status": True, "data": [{"name": "GTBank", "code": "058", "slug": "gtb", "active": True}]},
        status=200,
    )
    responses.add(
        responses.GET,
        f"{settings.PAYSTACK_BASE_URL}/bank/resolve",
        json={"status": True, "data": {"account_number": "0123456789", "account_name": "MAMA EZE"}},
        status=200,
    )
    responses.add(
        responses.POST,
        f"{settings.PAYSTACK_BASE_URL}/transferrecipient",
        json={"status": True, "data": {"recipient_code": "RCP_mama_001"}},
        status=200,
    )


@pytest.mark.django_db(transaction=True)
@responses.activate
def test_full_salary_webhook_auto_split_transfers_and_idempotency(verified_user, anon_client):
    _mock_beneficiary_paystack()
    wallet = create_wallet(user=verified_user, name="Emergency", category="emergency", target_amount_minor=40_000_000)
    benef = create_beneficiary(
        user=verified_user,
        name="Mom",
        category="family",
        bank_code="058",
        account_number="0123456789",
    )

    # One rule per destination enforced (FR-14)
    r_benef = create_split_rule(
        user=verified_user,
        name="10% Mom",
        destination_type="beneficiary",
        destination_id=benef.id,
        method="percentage",
        fixed_amount_minor=None,
        percentage_bps=1000,
        priority=1,
    )
    r_wal = create_split_rule(
        user=verified_user,
        name="200k Emergency",
        destination_type="wallet",
        destination_id=wallet.id,
        method="fixed",
        fixed_amount_minor=20_000_000,
        percentage_bps=None,
        priority=2,
    )
    client = auth_client(verified_user)
    dup_rule = client.post(
        "/api/v1/split-rules",
        {
            "name": "Duplicate Wallet Rule",
            "destination_type": "wallet",
            "destination_id": str(wallet.id),
            "method": "fixed",
            "fixed_amount_minor": 1000,
            "priority": 3,
        },
        format="json",
    )
    assert dup_rule.status_code == 409
    assert dup_rule.json()["error"]["code"] == "rule_exists_for_destination"
    assert dup_rule.json()["error"]["details"]["existing_rule_id"] == str(r_wal.id)

    activate_or_resume_rule(rule=r_benef)
    activate_or_resume_rule(rule=r_wal)

    # Bad webhook signature rejected
    r_bad = anon_client.post("/api/v1/webhooks/paystack", data=b"{}", content_type="application/json", HTTP_X_PAYSTACK_SIGNATURE="bad")
    assert r_bad.status_code == 401

    # Paystack charge.success webhook for 600,000 NGN (60,000,000 kobo)
    webhook_payload = {
        "event": "charge.success",
        "data": {
            "id": 9001,
            "reference": "PSK_SAL_001",
            "amount": 60_000_000,
            "fees": 0,
            "channel": "dedicated_nuban",
            "status": "success",
            "domain": "test",
            "customer": {"customer_code": "CUS_test_chidi"},
        },
    }
    responses.add(
        responses.GET,
        f"{settings.PAYSTACK_BASE_URL}/transaction/verify/PSK_SAL_001",
        json={"status": True, "data": webhook_payload["data"]},
        status=200,
    )
    responses.add(
        responses.POST,
        f"{settings.PAYSTACK_BASE_URL}/transfer",
        json={"status": True, "data": {"id": 501, "transfer_code": "TRF_501", "status": "pending"}},
        status=200,
    )

    body, sig = sign_paystack(webhook_payload)
    r_wh = anon_client.post("/api/v1/webhooks/paystack", data=body, content_type="application/json", HTTP_X_PAYSTACK_SIGNATURE=sig)
    assert r_wh.status_code == 200

    # Posting exact same webhook again must be a no-op (FR-07, FR-28)
    r_wh2 = anon_client.post("/api/v1/webhooks/paystack", data=body, content_type="application/json", HTTP_X_PAYSTACK_SIGNATURE=sig)
    assert r_wh2.status_code == 200
    assert SalaryPayment.objects.count() == 1
    assert SplitExecution.objects.count() == 1

    execution = SplitExecution.objects.first()
    assert execution.status == SplitExecution.Status.PENDING  # awaiting beneficiary transfer webhook
    assert get_wallet_balance(wallet) == 20_000_000
    assert get_user_salary_balance(verified_user) == 34_000_000  # 60m - 20m wallet - 6m reserved

    transfer = Transfer.objects.first()
    assert transfer.status == Transfer.Status.PENDING
    assert transfer.amount_minor == 6_000_000

    # Now Paystack fires transfer.success webhook
    t_payload = {
        "event": "transfer.success",
        "data": {"id": 501, "reference": transfer.reference, "transfer_code": "TRF_501", "status": "success"},
    }
    tb, tsig = sign_paystack(t_payload)
    assert anon_client.post("/api/v1/webhooks/paystack", data=tb, content_type="application/json", HTTP_X_PAYSTACK_SIGNATURE=tsig).status_code == 200

    execution.refresh_from_db()
    transfer.refresh_from_db()
    assert transfer.status == Transfer.Status.SUCCESS
    assert execution.status == SplitExecution.Status.SUCCESSFUL
    assert execution.total_wallets_minor == 20_000_000
    assert execution.total_beneficiaries_minor == 6_000_000
    assert execution.remaining_minor == 34_000_000
    assert global_balance_check() is True

    # Out-of-order stale webhook (failed after success) MUST NOT regress finalized state
    stale = {"event": "transfer.failed", "data": {"id": 501, "reference": transfer.reference, "status": "failed"}}
    sb, ssig = sign_paystack(stale)
    anon_client.post("/api/v1/webhooks/paystack", data=sb, content_type="application/json", HTTP_X_PAYSTACK_SIGNATURE=ssig)
    transfer.refresh_from_db()
    assert transfer.status == Transfer.Status.SUCCESS

    # Cannot delete non-empty wallet (FR-09)
    assert client.delete(f"/api/v1/wallets/{wallet.id}").status_code == 409

    # Move money from Wallet back to Salary Account (FR-11)
    r_prev = client.post(f"/api/v1/wallets/{wallet.id}/move-to-salary/preview", {"amount_minor": 5_000_000}, format="json")
    assert r_prev.status_code == 200
    r_move = client.post(
        f"/api/v1/wallets/{wallet.id}/move-to-salary",
        {"amount_minor": 5_000_000},
        format="json",
        HTTP_IDEMPOTENCY_KEY="move-1",
    )
    assert r_move.status_code == 200
    # Replay same idempotency key does NOT move funds twice
    r_move_dup = client.post(
        f"/api/v1/wallets/{wallet.id}/move-to-salary",
        {"amount_minor": 5_000_000},
        format="json",
        HTTP_IDEMPOTENCY_KEY="move-1",
    )
    assert r_move_dup.status_code == 200
    assert get_wallet_balance(wallet) == 15_000_000
    assert get_user_salary_balance(verified_user) == 39_000_000
    assert global_balance_check() is True

    # Over-balance move rejected
    assert (
        client.post(
            f"/api/v1/wallets/{wallet.id}/move-to-salary",
            {"amount_minor": 99_000_000},
            format="json",
            HTTP_IDEMPOTENCY_KEY="move-over",
        ).status_code
        == 409
    )


@pytest.mark.django_db(transaction=True)
@responses.activate
def test_second_credit_same_cycle_run_now_and_transfer_failure_release(verified_user, anon_client):
    _mock_beneficiary_paystack()
    wallet = create_wallet(user=verified_user, name="Savings", category="savings")
    benef = create_beneficiary(user=verified_user, name="Dad", category="family", bank_code="058", account_number="0123456789")

    r_wal = create_split_rule(
        user=verified_user, name="Save 50k", destination_type="wallet", destination_id=wallet.id,
        method="fixed", fixed_amount_minor=5_000_000, percentage_bps=None, priority=1,
    )
    r_ben = create_split_rule(
        user=verified_user, name="Send 30k", destination_type="beneficiary", destination_id=benef.id,
        method="fixed", fixed_amount_minor=3_000_000, percentage_bps=None, priority=2,
    )
    activate_or_resume_rule(rule=r_wal)
    activate_or_resume_rule(rule=r_ben)

    # First salary credit -> auto-split runs, transfer FAILS via webhook -> reserved funds released back!
    wh1 = {
        "event": "charge.success",
        "data": {
            "id": 1001, "reference": "PSK_CYCLE_1", "amount": 10_000_000, "fees": 0,
            "channel": "dedicated_nuban", "status": "success", "domain": "test",
            "customer": {"customer_code": "CUS_test_chidi"},
        },
    }
    responses.add(responses.GET, f"{settings.PAYSTACK_BASE_URL}/transaction/verify/PSK_CYCLE_1", json={"status": True, "data": wh1["data"]}, status=200)
    responses.add(responses.POST, f"{settings.PAYSTACK_BASE_URL}/transfer", json={"status": True, "data": {"id": 601, "transfer_code": "TRF_601", "status": "pending"}}, status=200)
    b1, s1 = sign_paystack(wh1)
    assert anon_client.post("/api/v1/webhooks/paystack", data=b1, content_type="application/json", HTTP_X_PAYSTACK_SIGNATURE=s1).status_code == 200

    t1 = Transfer.objects.first()
    fail_wh = {"event": "transfer.failed", "data": {"id": 601, "reference": t1.reference, "status": "failed", "complete_message": "Bank declined"}}
    fb, fs = sign_paystack(fail_wh)
    assert anon_client.post("/api/v1/webhooks/paystack", data=fb, content_type="application/json", HTTP_X_PAYSTACK_SIGNATURE=fs).status_code == 200

    ex1 = SplitExecution.objects.get(trigger="auto")
    assert ex1.status == SplitExecution.Status.PARTIALLY_COMPLETED
    # Salary had 10m: 5m went to wallet, 3m failed & returned -> 5m remains in salary account!
    assert get_wallet_balance(wallet) == 5_000_000
    assert get_user_salary_balance(verified_user) == 5_000_000
    assert global_balance_check() is True

    # Second salary credit in the SAME cycle -> auto-split does NOT double-run; remains available for Run Now
    wh2 = {
        "event": "charge.success",
        "data": {
            "id": 1002, "reference": "PSK_CYCLE_2", "amount": 10_000_000, "fees": 0,
            "channel": "dedicated_nuban", "status": "success", "domain": "test",
            "customer": {"customer_code": "CUS_test_chidi"},
        },
    }
    responses.add(responses.GET, f"{settings.PAYSTACK_BASE_URL}/transaction/verify/PSK_CYCLE_2", json={"status": True, "data": wh2["data"]}, status=200)
    b2, s2 = sign_paystack(wh2)
    assert anon_client.post("/api/v1/webhooks/paystack", data=b2, content_type="application/json", HTTP_X_PAYSTACK_SIGNATURE=s2).status_code == 200
    assert SplitExecution.objects.filter(trigger="auto").count() == 1
    assert SalaryPayment.objects.get(provider_reference="PSK_CYCLE_2").split_status == "unprocessed"

    # Manual Run Now splits the unprocessed payment once; timeout on transfer marks UNKNOWN -> reconcile 404 -> retries safely
    client = auth_client(verified_user)
    assert client.get("/api/v1/splits/preview").status_code == 200

    responses.add(responses.POST, f"{settings.PAYSTACK_BASE_URL}/transfer", body=requests.Timeout("read timed out"))
    r_run = client.post("/api/v1/splits/run-now", HTTP_IDEMPOTENCY_KEY="run-now-1")
    assert r_run.status_code == 201

    # Replaying same key returns same execution; new key gets 409 no_unallocated_funds
    r_run_replay = client.post("/api/v1/splits/run-now", HTTP_IDEMPOTENCY_KEY="run-now-1")
    assert r_run_replay.status_code == 201
    assert r_run_replay.json()["id"] == r_run.json()["id"]
    assert client.post("/api/v1/splits/run-now", HTTP_IDEMPOTENCY_KEY="run-now-2").status_code == 409

    t2 = Transfer.objects.exclude(id=t1.id).get()
    assert t2.status == Transfer.Status.UNKNOWN  # never blindly marked failed on timeout!
    Transfer.objects.filter(id=t2.id).update(updated_at=timezone.now() - timedelta(minutes=10))

    # Reconcile finds 404 at provider -> moves to RETRYING -> dispatch reuses SAME reference -> succeeds
    responses.add(responses.GET, f"{settings.PAYSTACK_BASE_URL}/transfer/verify/{t2.reference}", json={"status": False, "message": "Transfer not found"}, status=404)
    assert reconcile_pending_transfers(min_age_minutes=5) == 1
    t2.refresh_from_db()
    assert t2.status == Transfer.Status.RETRYING

    responses.add(responses.POST, f"{settings.PAYSTACK_BASE_URL}/transfer", json={"status": True, "data": {"id": 602, "transfer_code": "TRF_602", "status": "success"}}, status=200)
    dispatch_transfer(t2.id)
    t2.refresh_from_db()
    assert t2.status == Transfer.Status.SUCCESS
    assert global_balance_check() is True


@responses.activate
def test_paystack_starter_sandbox_fallback_only_in_test_mode(unverified_user, settings):
    from apps.payments.paystack.adapter import PaystackProvider
    from apps.payments.ports import ProviderError, TransferRequest

    provider = PaystackProvider()
    settings.PAYSTACK_SECRET_KEY = "sk_test_starter_account"
    settings.PAYSTACK_STARTER_SANDBOX_FALLBACK = True

    # 1. Starter DVA restriction in test mode falls back cleanly using real customer_code
    responses.add(
        responses.POST,
        f"{settings.PAYSTACK_BASE_URL}/customer",
        json={"status": True, "data": {"customer_code": "CUS_starter_1"}},
        status=200,
    )
    responses.add(
        responses.POST,
        f"{settings.PAYSTACK_BASE_URL}/dedicated_account",
        json={"status": False, "message": "Dedicated NUBAN is not available for your business", "code": "feature_unavailable"},
        status=400,
    )
    va = provider.create_virtual_account(user=unverified_user)
    assert va.status == "active"
    assert va.provider_customer_code == "CUS_starter_1"
    assert len(va.account_number) == 10
    assert "Starter Sandbox" in va.bank_name

    # 2. Starter transfer restriction in test mode falls back cleanly
    responses.add(
        responses.POST,
        f"{settings.PAYSTACK_BASE_URL}/transfer",
        json={"status": False, "message": "You cannot initiate third party payouts as a starter business"},
        status=400,
    )
    tr = provider.transfer(
        TransferRequest(reference="ps-starter-1", amount_minor=100_000, currency="NGN", recipient_code="RCP_1", reason="Test")
    )
    assert tr.status == "success"
    assert tr.provider_reference == "ps-starter-1"

    # 3. NEVER falls back with a live key (sk_live_...)
    settings.PAYSTACK_SECRET_KEY = "sk_live_real_key"
    responses.add(
        responses.POST,
        f"{settings.PAYSTACK_BASE_URL}/dedicated_account",
        json={"status": False, "message": "Dedicated NUBAN is not available for your business", "code": "feature_unavailable"},
        status=400,
    )
    va_live = provider.create_virtual_account(user=unverified_user, existing_customer_code="CUS_starter_1")
    assert va_live.status == "failed"

    responses.add(
        responses.POST,
        f"{settings.PAYSTACK_BASE_URL}/transfer",
        json={"status": False, "message": "You cannot initiate third party payouts as a starter business"},
        status=400,
    )
    with pytest.raises(ProviderError):
        provider.transfer(
            TransferRequest(reference="ps-live-1", amount_minor=100_000, currency="NGN", recipient_code="RCP_1", reason="Live")
        )
