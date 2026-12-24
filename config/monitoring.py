"""Operational logs: no URLs, query strings, exception payloads, user identifiers or form data."""
import logging
import time
from uuid import uuid4

from django.conf import settings
from django.http import HttpResponse
from operations.ratelimit import RateLimitUnavailable

logger = logging.getLogger("muller.runtime")


class RuntimeMonitoringMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def process_exception(self, request, exception):
        if isinstance(exception, RateLimitUnavailable):
            return HttpResponse("Сервис временно недоступен. Попробуйте позже.", status=503)
        return None

    def __call__(self, request):
        start = time.monotonic()
        request_id = uuid4().hex
        request.runtime_request_id = request_id
        response = self.get_response(request)
        duration = round((time.monotonic() - start) * 1000)
        response["X-Request-ID"] = request_id
        if response.status_code >= 500 or duration >= settings.SLOW_REQUEST_MS:
            match = getattr(request, "resolver_match", None)
            route = getattr(match, "url_name", None) or "unknown"
            level = logging.ERROR if response.status_code >= 500 else logging.WARNING
            # The route is a declared name, not the incoming path (signed guest links contain secrets).
            logger.log(level, "request_id=%s route=%s status=%s duration_ms=%s", request_id, route, response.status_code, duration)
        return response
