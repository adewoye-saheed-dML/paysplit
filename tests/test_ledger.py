"""Double-entry ledger correctness, immutability, and idempotency tests (FR-27)."""
import pytest

from apps.ledger.models import JournalEntry, JournalLine
from apps.ledger.services import (
    LedgerImbalanceError,
    get_balance,
    get_or_create_salary_ledger_account,
    get_system_account,
    global_balance_check,
    post_journal,
)


def test_balanced_posting_idempotency_and_immutability(verified_user):
    cash = get_system_account("PAYSTACK_CASH")
    sal = get_or_create_salary_ledger_account(verified_user)

    e1 = post_journal(reference="test-ref-1", kind="salary_received", lines=[(cash, 500_000, 0), (sal, 0, 500_000)])
    # Replay same reference -> returns exact same entry, no duplicate lines
    e2 = post_journal(reference="test-ref-1", kind="salary_received", lines=[(cash, 500_000, 0), (sal, 0, 500_000)])
    assert e1.id == e2.id
    assert JournalEntry.objects.filter(reference="test-ref-1").count() == 1
    assert get_balance(cash) == 500_000
    assert get_balance(sal) == 500_000
    assert global_balance_check() is True

    # Immutability enforced
    e1.memo = "tampered"
    with pytest.raises(RuntimeError):
        e1.save()
    with pytest.raises(RuntimeError):
        e1.delete()

    line = JournalLine.objects.first()
    line.debit_minor = 1
    with pytest.raises(RuntimeError):
        line.save()
    with pytest.raises(RuntimeError):
        line.delete()


def test_imbalanced_or_invalid_journal_rejected(verified_user):
    cash = get_system_account("PAYSTACK_CASH")
    sal = get_or_create_salary_ledger_account(verified_user)

    with pytest.raises(LedgerImbalanceError):
        post_journal(reference="bad-1", kind="test", lines=[(cash, 500, 0), (sal, 0, 400)])

    with pytest.raises(LedgerImbalanceError):
        post_journal(reference="bad-2", kind="test", lines=[(cash, 0, 0), (sal, 0, 0)])

    with pytest.raises(LedgerImbalanceError):
        post_journal(reference="bad-3", kind="test", lines=[(cash, 100, 100), (sal, 100, 100)])

    assert JournalEntry.objects.filter(reference__startswith="bad-").count() == 0
