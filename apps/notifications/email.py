"""Minimal transactional email sender. Notifications app will build on this."""
import logging

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string

logger = logging.getLogger(__name__)


def send_templated_email(*, to: str, template: str, subject: str, context: dict) -> bool:
    """Render templates/emails/<template>.txt (+ optional .html) and send. Returns success."""
    ctx = {"frontend_url": settings.FRONTEND_URL, **context}
    text_body = render_to_string(f"emails/{template}.txt", ctx)
    try:
        html_body = render_to_string(f"emails/{template}.html", ctx)
    except Exception:  # noqa: BLE001 - html template is optional
        html_body = None
    msg = EmailMultiAlternatives(subject=subject, body=text_body, from_email=settings.DEFAULT_FROM_EMAIL, to=[to])
    if html_body:
        msg.attach_alternative(html_body, "text/html")
    try:
        msg.send()
        logger.info("email_sent", extra={"template": template})
        return True
    except Exception:  # noqa: BLE001 - never break the request because email failed
        logger.exception("email_send_failed", extra={"template": template})
        return False
