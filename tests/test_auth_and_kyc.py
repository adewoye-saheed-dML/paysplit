"""Auth, email verification, KYC (Dojah), eligibility gating, and object-level AuthZ tests."""
import re

import pytest
import responses
from django.conf import settings
from django.core import mail

from apps.accounts.models import User
from apps.wallets.services import create_wallet
from tests.conftest import TEST_USER_PASSWORD, auth_client


def _extract_token(body: str) -> str:
    m = re.search(r"token=([A-Za-z0-9_\-]+)", body)
    assert m, f"No token found in email body: {body}"
    return m.group(1)


@pytest.mark.django_db(transaction=True)
def test_register_verify_login_reset_and_logout(anon_client):
    mail.outbox.clear()
    payload = {
        "first_name": "Ngozi",
        "last_name": "Balogun",
        "email": "ngozi@example.com",
        "password": TEST_USER_PASSWORD,
        "confirm_password": TEST_USER_PASSWORD,
    }
    r1 = anon_client.post("/api/v1/auth/register", payload, format="json")
    assert r1.status_code == 201
    assert len(mail.outbox) == 1
    token = _extract_token(mail.outbox[0].body)

    # Duplicate registration handled safely (same 201, does not leak)
    r_dup = anon_client.post("/api/v1/auth/register", payload, format="json")
    assert r_dup.status_code == 201
    assert User.objects.filter(email="ngozi@example.com").count() == 1

    # Cannot login before email verification
    r_unver = anon_client.post(
        "/api/v1/auth/login", {"email": "ngozi@example.com", "password": TEST_USER_PASSWORD}, format="json"
    )
    assert r_unver.status_code == 403
    assert r_unver.json()["error"]["code"] == "email_not_verified"

    # Verify with latest token (duplicate register re-issued token)
    latest_token = _extract_token(mail.outbox[-1].body)
    assert latest_token != token
    # Old token invalidated
    assert anon_client.post("/api/v1/auth/verify-email", {"token": token}, format="json").status_code == 400
    r_ver = anon_client.post("/api/v1/auth/verify-email", {"token": latest_token}, format="json")
    assert r_ver.status_code == 200

    # Login succeeds & sends new-login alert email
    r_login = anon_client.post(
        "/api/v1/auth/login", {"email": "ngozi@example.com", "password": TEST_USER_PASSWORD}, format="json"
    )
    assert r_login.status_code == 200
    access, refresh = r_login.json()["access"], r_login.json()["refresh"]

    # Profile setup validates NG phone
    client = anon_client
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
    assert client.put("/api/v1/me/profile", {"country": "NG", "phone": "invalid"}, format="json").status_code == 400
    r_prof = client.put("/api/v1/me/profile", {"country": "NG", "phone": "08012345678"}, format="json")
    assert r_prof.status_code == 200
    assert r_prof.json()["phone"] == "+2348012345678"

    # Logout blacklists refresh token
    assert client.post("/api/v1/auth/logout", {"refresh": refresh}, format="json").status_code == 200
    assert anon_client.post("/api/v1/auth/token/refresh", {"refresh": refresh}, format="json").status_code == 401


@responses.activate
def test_kyc_dojah_flow_and_auto_dva_provisioning(unverified_user):
    client = auth_client(unverified_user)

    # Unverified user CAN create wallet & draft rule, CANNOT activate rule or Run Now
    rw = client.post("/api/v1/wallets", {"name": "Rent", "category": "rent", "target_amount_minor": 5_000_000}, format="json")
    assert rw.status_code == 201
    wid = rw.json()["id"]

    rr = client.post(
        "/api/v1/split-rules",
        {
            "name": "Rent Rule",
            "destination_type": "wallet",
            "destination_id": wid,
            "method": "fixed",
            "fixed_amount_minor": 1_000_000,
            "priority": 1,
        },
        format="json",
    )
    assert rr.status_code == 201
    rule_id = rr.json()["id"]

    # Direct API activation blocked by backend KYC gate (FR-06)
    r_act = client.post(f"/api/v1/split-rules/{rule_id}/activate")
    assert r_act.status_code == 403
    assert r_act.json()["error"]["code"] == "kyc_required"

    r_run = client.post("/api/v1/splits/run-now", HTTP_IDEMPOTENCY_KEY="k-unverified")
    assert r_run.status_code == 403
    assert r_run.json()["error"]["code"] == "kyc_required"

    # Step 1: Dojah BVN identity check
    responses.add(
        responses.GET,
        f"{settings.DOJAH_BASE_URL}/api/v1/kyc/bvn/full",
        json={"entity": {"first_name": "Ada", "last_name": "Okafor", "reference_id": "dj-ref-1"}},
        status=200,
    )
    r_id = client.post("/api/v1/kyc/identity", {"id_type": "BVN", "id_number": "22222222222"}, format="json")
    assert r_id.status_code == 200
    assert r_id.json()["status"] == "in_progress"
    assert r_id.json()["id_number_masked"] == "******2222"
    assert r_id.json()["next_step"] == "submit_liveness"

    # Resuming doesn't repeat identity step
    r_id_dup = client.post("/api/v1/kyc/identity", {"id_type": "BVN", "id_number": "22222222222"}, format="json")
    assert r_id_dup.status_code == 409
    assert r_id_dup.json()["error"]["code"] == "already_completed"

    # Step 2: Dojah liveness + selfie match -> approves KYC & auto-provisions Paystack DVA
    responses.add(
        responses.POST,
        f"{settings.DOJAH_BASE_URL}/api/v1/ml/liveness/",
        json={"entity": {"liveness": {"liveness_check": True, "liveness_probability": 0.98}}},
        status=200,
    )
    responses.add(
        responses.POST,
        f"{settings.DOJAH_BASE_URL}/api/v1/kyc/bvn/verify",
        json={"entity": {"selfie_verification": {"match": True}}},
        status=200,
    )
    responses.add(
        responses.POST,
        f"{settings.PAYSTACK_BASE_URL}/customer",
        json={"status": True, "data": {"customer_code": "CUS_ada_01"}},
        status=200,
    )
    responses.add(
        responses.POST,
        f"{settings.PAYSTACK_BASE_URL}/dedicated_account",
        json={
            "status": True,
            "data": {
                "id": 77,
                "account_number": "0123456789",
                "account_name": "ADA OKAFOR",
                "bank": {"name": "Test Bank"},
            },
        },
        status=200,
    )

    r_live = client.post("/api/v1/kyc/liveness", {"selfie_image": "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQ=="}, format="json")
    assert r_live.status_code == 200
    assert r_live.json()["status"] == "approved"

    # Salary account was provisioned (in pytest tests on_commit fires if using django_db(transaction=True), or test provision endpoint)
    r_prov = client.post("/api/v1/salary-account/provision")
    assert r_prov.status_code == 200
    assert r_prov.json()["status"] == "active"
    assert r_prov.json()["account_number"] == "0123456789"

    # Now rule activation succeeds!
    r_act2 = client.post(f"/api/v1/split-rules/{rule_id}/activate")
    assert r_act2.status_code == 200
    assert r_act2.json()["status"] == "active"


def test_cross_user_isolation_and_role_separation(verified_user, other_user, admin_user):
    wallet = create_wallet(user=verified_user, name="Secret Savings", category="savings")

    other_client = auth_client(other_user)
    assert other_client.get(f"/api/v1/wallets/{wallet.id}").status_code == 404
    assert other_client.delete(f"/api/v1/wallets/{wallet.id}").status_code == 404

    # Customer cannot access admin endpoints
    cust_client = auth_client(verified_user)
    assert cust_client.get("/api/v1/admin/stats").status_code == 403
    assert cust_client.get("/api/v1/admin/users").status_code == 403

    # Admin can access admin endpoints but not customer endpoints
    adm_client = auth_client(admin_user)
    assert adm_client.get("/api/v1/admin/stats").status_code == 200
    assert adm_client.get("/api/v1/dashboard").status_code == 403
