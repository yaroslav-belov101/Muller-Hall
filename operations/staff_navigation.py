"""Allowlisted local destinations for forms on the staff workspace."""
from urllib.parse import urlsplit

from django.urls import reverse


def allowed_return_to(raw, routes):
    if not isinstance(raw, str) or not raw or len(raw) > 2000 or any(ord(c) < 32 or c == "\\" for c in raw):
        return None
    try:
        parts = urlsplit(raw)
    except ValueError:
        return None
    if parts.scheme or parts.netloc or parts.fragment or raw.startswith("//"):
        return None
    if parts.path not in {reverse(route) for route in routes}:
        return None
    return raw
