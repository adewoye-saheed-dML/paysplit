import hashlib
import hmac
import json
import os
import secrets

import pytest
from django.conf import settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from apps.accounts.models import User
from apps.core.crypto import encrypt
from apps.kyc.models import KycStatus, KycVerification
from apps.ledger.services import get_or_create_salary_ledger_account
from apps.payments.models import SalaryAccount

TEST_USER_PASSWORD = os.environ.setdefault("TEST_USER_PASSWORD", f"Test-{secrets.token_urlsafe(12)}Aa1!")
TEST_ADMIN_PASSWORD = os.environ.setdefault("TEST_ADMIN_PASSWORD", f"Admin-{secrets.token_urlsafe(12)}Aa1!")


def sign_paystack(payload: dict) -> tuple[bytes, str]:
    body = json.dumps(payload).encode()
    sig = hmac.new(settings.PAYSTACK_SECRET_KEY.encode(), body, hashlib.sha512).hexdigest()
    return body, sig


def auth_client(user: User) -> APIClient:
    client = APIClient()
    refresh = RefreshToken.for_user(user)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}")
    return client


@pytest.fixture
def anon_client():
    return APIClient()


@pytest.fixture
def unverified_user(db):
    return User.objects.create_user(
        email="ada@example.com",
        password=TEST_USER_PASSWORD,
        first_name="Ada",
        last_name="Okafor",
        country="NG",
        phone="+2348012345678",
        email_verified_at=timezone.now(),
    )


@pytest.fixture
def verified_user(db):
    user = User.objects.create_user(
        email="chidi@example.com",
        password=TEST_USER_PASSWORD,
        first_name="Chidi",
        last_name="Eze",
        country="NG",
        phone="+2348098765432",
        email_verified_at=timezone.now(),
        expected_salary_day=25,
    )
    KycVerification.objects.create(
        user=user,
        status=KycStatus.APPROVED,
        provider="dojah",
        country="NG",
        id_type="BVN",
        id_number_encrypted=encrypt("22222222222"),
        id_number_last4="2222",
        identity_status="passed",
        liveness_status="passed",
        approved_at=timezone.now(),
    )
    ledger_acct = get_or_create_salary_ledger_account(user)
    SalaryAccount.objects.create(
        user=user,
        provider="paystack",
        status=SalaryAccount.Status.ACTIVE,
        provider_customer_code="CUS_test_chidi",
        provider_account_id="12345",
        account_number="9900112233",
        account_name="CHIDI EZE",
        bank_name="Test Bank",
        ledger_account=ledger_acct,
    )
    return user


@pytest.fixture
def other_user(db):
    return User.objects.create_user(
        email="other@example.com",
        password=TEST_USER_PASSWORD,
        first_name="Bola",
        last_name="Ade",
        country="NG",
        phone="+2348033334444",
        email_verified_at=timezone.now(),
    )


@pytest.fixture
def admin_user(db):
    return User.objects.create_superuser(
        email="admin@paysplit.test",
        password=TEST_ADMIN_PASSWORD,
        first_name="Ops",
        last_name="Admin",
    )
