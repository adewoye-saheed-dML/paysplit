"""Uniform API error format: {"error": {"code", "message", "details"}}."""
import logging

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.http import Http404
from rest_framework import exceptions, status
from rest_framework.response import Response
from rest_framework.views import exception_handler

logger = logging.getLogger(__name__)


class DomainError(exceptions.APIException):
    """Base class for business-rule errors with a stable machine-readable code."""

    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "domain_error"
    default_detail = "The request could not be completed."

    def __init__(self, message: str | None = None, *, details: dict | None = None, code: str | None = None):
        super().__init__(detail=message or self.default_detail, code=code or self.default_code)
        self.error_code = code or self.default_code
        self.details = details or {}


class KycRequired(DomainError):
    status_code = 403
    default_code = "kyc_required"
    default_detail = "Complete identity verification to perform this action."


class EmailNotVerified(DomainError):
    status_code = 403
    default_code = "email_not_verified"
    default_detail = "Verify your email address to continue."


class SalaryAccountNotReady(DomainError):
    status_code = 409
    default_code = "salary_account_not_ready"
    default_detail = "Your salary account is not active yet."


class InsufficientFunds(DomainError):
    status_code = 409
    default_code = "insufficient_funds"
    default_detail = "Insufficient funds."


class LimitExceeded(DomainError):
    status_code = 403
    default_code = "limit_exceeded"
    default_detail = "This action exceeds your transaction limits."


class Conflict(DomainError):
    status_code = 409
    default_code = "conflict"
    default_detail = "The request conflicts with the current state."


class IdempotencyConflict(DomainError):
    status_code = 409
    default_code = "idempotency_conflict"
    default_detail = "This Idempotency-Key was already used with a different request."


class ProviderUnavailable(DomainError):
    status_code = 503
    default_code = "provider_unavailable"
    default_detail = "A payment or verification provider is temporarily unavailable. Please try again later."


_CODE_BY_EXC = {
    exceptions.ValidationError: "validation_error",
    exceptions.NotAuthenticated: "not_authenticated",
    exceptions.AuthenticationFailed: "authentication_failed",
    exceptions.PermissionDenied: "permission_denied",
    exceptions.NotFound: "not_found",
    exceptions.MethodNotAllowed: "method_not_allowed",
    exceptions.Throttled: "rate_limited",
    exceptions.ParseError: "parse_error",
    exceptions.UnsupportedMediaType: "unsupported_media_type",
}


def api_exception_handler(exc, context):
    if isinstance(exc, Http404):
        exc = exceptions.NotFound()
    elif isinstance(exc, DjangoPermissionDenied):
        exc = exceptions.PermissionDenied()

    response = exception_handler(exc, context)
    if response is None:
        logger.exception("unhandled_api_error", exc_info=exc)
        return Response(
            {"error": {"code": "server_error", "message": "An unexpected error occurred.", "details": {}}},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    if isinstance(exc, DomainError):
        code, message, details = exc.error_code, str(exc.detail), exc.details
    elif isinstance(exc, exceptions.ValidationError):
        code, message, details = "validation_error", "Some fields are invalid.", response.data
    else:
        code = _CODE_BY_EXC.get(type(exc), getattr(exc, "default_code", "error"))
        detail = response.data.get("detail", "") if isinstance(response.data, dict) else response.data
        message, details = str(detail), {}
        if isinstance(exc, exceptions.Throttled) and exc.wait:
            details = {"retry_after_seconds": int(exc.wait)}

    response.data = {"error": {"code": code, "message": message, "details": details}}
    return response
