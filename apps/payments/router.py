"""Payment provider router (Scope Appendix B)."""
from apps.payments.paystack.adapter import PaystackProvider
from apps.payments.ports import PaymentProvider


def payment_provider_for(user=None) -> PaymentProvider:
    # Payments are not region-locked; Paystack is the configured sandbox rail.
    return PaystackProvider()
