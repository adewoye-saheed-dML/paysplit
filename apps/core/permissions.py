from rest_framework.permissions import BasePermission

from apps.core.exceptions import EmailNotVerified


class IsCustomer(BasePermission):
    """Authenticated, email-verified, customer-role user."""

    message = "Customer access only."

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated and user.role == "customer"):
            return False
        if not user.email_verified_at:
            raise EmailNotVerified()
        return True


class IsPlatformAdmin(BasePermission):
    message = "Administrator access only."

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and user.role == "admin" and user.is_active)
