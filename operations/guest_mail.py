"""Opt-in service email; use an explicitly configured origin, never an incoming Host."""
from urllib.parse import urlsplit
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.utils.crypto import salted_hmac


def mail_enabled():
    if settings.MULLER_LOCAL:
        return True
    if not settings.GUEST_MAIL_ENABLED or not settings.EMAIL_HOST:
        return False
    try:
        origin = urlsplit(settings.PUBLIC_BASE_URL)
        # Reject credentials, paths, query strings, and malformed port numbers.
        port = origin.port
        return bool(origin.scheme == "https" and origin.hostname and not origin.username
                    and not origin.password and origin.path in ("", "/")
                    and not origin.query and not origin.fragment
                    and not any(c.isspace() or c == "\\" for c in settings.PUBLIC_BASE_URL))
    except ValueError:
        return False


def guest_email(raw):
    if raw in (None, ""):
        return ""
    if not isinstance(raw, str) or len(raw) > 254 or not mail_enabled():
        raise ValueError("Напоминания по email недоступны. Уберите адрес или свяжитесь с администратором.")
    address = raw.strip()
    if not address:
        return ""
    try:
        address.encode("utf-8")
        validate_email(address)
    except (ValidationError, UnicodeError):
        raise ValueError("Проверьте адрес электронной почты.") from None
    return address


def digest_email(fingerprint, email):
    # Old clients with no email retain exactly their v33 retry fingerprint.
    return salted_hmac("muller.guest-mail.v1", fingerprint + "\n" + email, algorithm="sha256").hexdigest() if email else fingerprint


def send_service_mail(address, subject, body):
    """At-most-once attempt is managed by caller; do not log personal data or signed URLs."""
    if not mail_enabled() or not address:
        return False
    try:
        return send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [address], fail_silently=False) == 1
    except Exception:
        return False


def absolute_link(path):
    return settings.PUBLIC_BASE_URL.rstrip("/") + path
