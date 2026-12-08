"""KYC orchestration services (FR-04, FR-05). Provider-agnostic via router."""
from django.db import transaction
from django.utils import timezone

from apps.audit.services import audit
from apps.core.crypto import decrypt, encrypt, mask
from apps.core.exceptions import Conflict, DomainError
from apps.kyc.models import KycAttempt, KycStatus, KycVerification
from apps.kyc.ports import NormalizedKycEvent
from apps.kyc.router import verification_provider_for
from apps.notifications.services import notify

MAX_KYC_ATTEMPTS = 3


def get_or_create_kyc(user) -> KycVerification:
    kyc, _ = KycVerification.objects.get_or_create(user=user, defaults={"country": user.country})
    return kyc


def next_step_for_kyc(kyc: KycVerification) -> str | None:
    if kyc.status == KycStatus.APPROVED:
        return None
    if kyc.status == KycStatus.PENDING_REVIEW:
        return "wait_for_review"
    if kyc.status == KycStatus.REJECTED:
        return "contact_support"
    if kyc.identity_status != KycVerification.StageStatus.PASSED:
        return "submit_identity"
    if kyc.liveness_status != KycVerification.StageStatus.PASSED:
        return "submit_liveness"
    return None


def _finalize_approved(kyc: KycVerification, *, request=None) -> None:
    kyc.status = KycStatus.APPROVED
    kyc.failure_reason = ""
    kyc.approved_at = timezone.now()
    kyc.save(update_fields=["status", "failure_reason", "approved_at", "updated_at"])

    audit("kyc.approved", actor=kyc.user, target=kyc, metadata={"provider": kyc.provider, "id_type": kyc.id_type}, request=request)
    notify(
        user=kyc.user,
        notif_type="kyc_approved",
        title="Identity verification approved",
        body="Your identity verification is complete. We are provisioning your dedicated salary account.",
        dedupe_key=f"kyc_approved:{kyc.user_id}:{kyc.approved_at.date().isoformat()}",
        email_template="kyc_result",
        email_subject="Your PaySplit identity verification is approved",
        email_context={"first_name": kyc.user.first_name, "status": "Approved", "next_step": "View your salary account"},
        mandatory=True,
    )

    from apps.payments.services import provision_salary_account_safe

    user_id = kyc.user_id
    transaction.on_commit(lambda: provision_salary_account_safe(user_id))


def submit_identity(*, user, id_type: str, id_number: str, request=None) -> KycVerification:
    if not user.profile_complete:
        raise DomainError("Complete profile setup (country and phone number) before KYC.", code="profile_incomplete")

    provider = verification_provider_for(user)
    kyc = get_or_create_kyc(user)

    if kyc.status == KycStatus.APPROVED:
        raise Conflict("Identity verification is already approved.", code="already_approved")
    if kyc.status == KycStatus.REJECTED:
        raise Conflict("Verification was rejected. Please contact support.", code="kyc_rejected")
    if kyc.identity_status == KycVerification.StageStatus.PASSED:
        raise Conflict(
            "Identity check already completed. Proceed to liveness verification.",
            code="already_completed",
            details={"next_step": "submit_liveness"},
        )

    result = provider.verify_identity(id_type=id_type, id_number=id_number, user=user)

    with transaction.atomic():
        kyc = KycVerification.objects.select_for_update().get(pk=kyc.pk)
        kyc.provider = provider.name
        kyc.country = user.country
        kyc.id_type = id_type
        kyc.id_number_encrypted = encrypt(id_number)
        kyc.id_number_last4 = id_number[-4:]
        kyc.attempts += 1
        if result.provider_reference:
            kyc.provider_reference = result.provider_reference

        if result.passed:
            kyc.identity_status = KycVerification.StageStatus.PASSED
            kyc.status = KycStatus.IN_PROGRESS
            kyc.failure_reason = ""
        elif result.status == "pending_review":
            kyc.identity_status = KycVerification.StageStatus.PENDING_REVIEW
            kyc.status = KycStatus.PENDING_REVIEW
            kyc.failure_reason = result.reason
        else:
            kyc.identity_status = KycVerification.StageStatus.FAILED
            kyc.failure_reason = result.reason
            kyc.status = KycStatus.REJECTED if kyc.attempts >= MAX_KYC_ATTEMPTS else KycStatus.ACTION_REQUIRED

        kyc.save()
        KycAttempt.objects.create(
            verification=kyc,
            stage="identity",
            result=result.status,
            redacted_response=result.redacted,
        )
        audit(
            "kyc.identity_submitted",
            actor=user,
            target=kyc,
            metadata={"id_type": id_type, "id_masked": mask(kyc.id_number_last4), "result": result.status},
            request=request,
        )
        if kyc.status in (KycStatus.ACTION_REQUIRED, KycStatus.REJECTED):
            notify(
                user=user,
                notif_type=f"kyc_{kyc.status}",
                title="Identity verification update",
                body=kyc.failure_reason or "Action required on your verification.",
                dedupe_key=f"kyc_identity:{kyc.user_id}:{kyc.attempts}",
                email_template="kyc_result",
                email_subject="Update on your PaySplit verification",
                email_context={
                    "first_name": user.first_name,
                    "status": kyc.get_status_display(),
                    "reason": kyc.failure_reason,
                    "next_step": next_step_for_kyc(kyc),
                },
                mandatory=True,
            )
    return kyc


def submit_liveness(*, user, selfie_b64: str, request=None) -> KycVerification:
    provider = verification_provider_for(user)
    kyc = get_or_create_kyc(user)

    if kyc.status == KycStatus.APPROVED:
        raise Conflict("Identity verification is already approved.", code="already_approved")
    if kyc.status == KycStatus.REJECTED:
        raise Conflict("Verification was rejected. Please contact support.", code="kyc_rejected")
    if kyc.identity_status != KycVerification.StageStatus.PASSED or not kyc.id_number_encrypted:
        raise Conflict(
            "Complete the identity verification step before liveness.",
            code="identity_step_required",
            details={"next_step": "submit_identity"},
        )

    id_number = decrypt(kyc.id_number_encrypted)
    result = provider.verify_liveness(selfie_b64=selfie_b64, id_type=kyc.id_type, id_number=id_number, user=user)

    with transaction.atomic():
        kyc = KycVerification.objects.select_for_update().get(pk=kyc.pk)
        kyc.attempts += 1
        if result.provider_reference:
            kyc.provider_reference = result.provider_reference

        KycAttempt.objects.create(
            verification=kyc,
            stage="liveness",
            result=result.status,
            redacted_response=result.redacted,
        )

        if result.passed:
            kyc.liveness_status = KycVerification.StageStatus.PASSED
            kyc.save(update_fields=["liveness_status", "attempts", "provider_reference", "updated_at"])
            _finalize_approved(kyc, request=request)
        elif result.status == "pending_review":
            kyc.liveness_status = KycVerification.StageStatus.PENDING_REVIEW
            kyc.status = KycStatus.PENDING_REVIEW
            kyc.failure_reason = result.reason
            kyc.save()
        else:
            kyc.liveness_status = KycVerification.StageStatus.FAILED
            kyc.failure_reason = result.reason
            kyc.status = KycStatus.REJECTED if kyc.attempts >= MAX_KYC_ATTEMPTS else KycStatus.ACTION_REQUIRED
            kyc.save()
            notify(
                user=user,
                notif_type=f"kyc_{kyc.status}",
                title="Liveness verification update",
                body=kyc.failure_reason or "Liveness check could not be confirmed.",
                dedupe_key=f"kyc_liveness:{kyc.user_id}:{kyc.attempts}",
                email_template="kyc_result",
                email_subject="Update on your PaySplit verification",
                email_context={
                    "first_name": user.first_name,
                    "status": kyc.get_status_display(),
                    "reason": kyc.failure_reason,
                    "next_step": next_step_for_kyc(kyc),
                },
                mandatory=True,
            )

        audit(
            "kyc.liveness_submitted",
            actor=user,
            target=kyc,
            metadata={"result": result.status, "overall_status": kyc.status},
            request=request,
        )
    return kyc


def apply_kyc_webhook_event(event: NormalizedKycEvent) -> None:
    kyc = None
    if event.provider_reference:
        kyc = KycVerification.objects.filter(provider_reference=event.provider_reference).first()
    if not kyc and event.user_email:
        kyc = KycVerification.objects.filter(user__email=event.user_email.lower()).first()
    if not kyc:
        return

    with transaction.atomic():
        kyc = KycVerification.objects.select_for_update().get(pk=kyc.pk)
        KycAttempt.objects.create(
            verification=kyc,
            stage="webhook",
            result=event.status,
            redacted_response={"status": event.status, "reason": event.reason},
        )
        if event.status == KycStatus.APPROVED and kyc.status != KycStatus.APPROVED:
            kyc.identity_status = KycVerification.StageStatus.PASSED
            kyc.liveness_status = KycVerification.StageStatus.PASSED
            kyc.save(update_fields=["identity_status", "liveness_status", "updated_at"])
            _finalize_approved(kyc)
        elif event.status in (KycStatus.REJECTED, KycStatus.ACTION_REQUIRED, KycStatus.PENDING_REVIEW):
            if kyc.status != KycStatus.APPROVED:
                kyc.status = event.status
                kyc.failure_reason = event.reason
                kyc.save(update_fields=["status", "failure_reason", "updated_at"])
