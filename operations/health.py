"""Minimal probes and chief-only status. Do not expose host names, paths, credentials or exception text."""
from pathlib import Path
import time
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import connection, DatabaseError
from django.http import JsonResponse
from django.shortcuts import render
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from config.version import RELEASE_VERSION
from . import mfa, ratelimit, mail_delivery
from .models import ArchivedRequestTotal, Customer, GuestRequest, MenuItem, MenuItemEvent, ServiceOrder, ServiceOrderLine, ServiceOrderEvent, PlannedShift, StaffMFA, VisitReminder, WaitlistEntry
from .roles import staff_role, CHIEF


def runtime_checks():
    result = {"database": False, "cache": False, "mfa_key": True}
    try:
        # A schema check, not only TCP connectivity.
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        GuestRequest.objects.filter(reminder_email__isnull=False, cancellation_reason__isnull=False, crm_name_search__isnull=False, crm_phone_search__isnull=False).exists()
        Customer.objects.filter(preferred_service__isnull=False, preferred_seating__isnull=False).exists()
        MenuItem.objects.filter(stock_quantity__isnull=False, stock_threshold__isnull=False).exists()
        MenuItemEvent.objects.filter(kind="stock").exists()
        ServiceOrder.objects.filter(revision__gte=1).exists()
        ServiceOrderLine.objects.filter(quantity__gte=1).exists()
        ServiceOrderEvent.objects.filter(action="open").exists()
        ArchivedRequestTotal.objects.filter(no_show_count__gte=0, guest_cancel_count__gte=0, staff_cancel_count__gte=0).exists()
        VisitReminder.objects.filter(mail_claimed_at__isnull=True, mail_attempts__gte=0).exists()
        WaitlistEntry.objects.filter(mail_claimed_at__isnull=True, mail_attempts__gte=0).exists()
        PlannedShift.objects.filter(cancelled_at__isnull=True, revision__gte=1).exists()
        sample = StaffMFA.objects.only("encrypted_secret").first()
        result["database"] = True
        result["mfa_key"] = not (sample or settings.STAFF_MFA_REQUIRED) or mfa.configured()
        if sample and result["mfa_key"]:
            try:
                mfa.decrypt_secret(sample.encrypted_secret)
            except mfa.MFAUnavailable:
                result["mfa_key"] = False
    except Exception:
        result["mfa_key"] = False
    key = "health:probe:" + uuid4().hex
    try:
        cache.set(key, 1, timeout=10)
        result["cache"] = cache.get(key) == 1
        cache.delete(key)
        if ratelimit.redis_url():
            result["cache"] = result["cache"] and bool(ratelimit.redis_client(ratelimit.redis_url()).ping())
    except Exception:
        result["cache"] = False
    return result


def backup_status(directory=None, now=None):
    """Only file age/presence here; restore verification is a separate command."""
    try:
        directory = Path(directory or settings.BACKUP_DIR)
        suffix = "*.dump" if connection.vendor == "postgresql" else "*.sqlite3.gz"
        files = [p for p in directory.glob("muller-" + suffix) if p.is_file() and not p.is_symlink()]
        if not files:
            return {"present": False, "fresh": False, "age_hours": None}
        latest = max(files, key=lambda p:p.stat().st_mtime)
        age = max(0, ((now if now is not None else time.time()) - latest.stat().st_mtime)/3600)
        return {"present": True, "fresh": age <= settings.BACKUP_MAX_AGE_HOURS, "age_hours": round(age, 1)}
    except OSError:
        return {"present": False, "fresh": False, "age_hours": None}


@never_cache
@require_GET
def live(request):
    return JsonResponse({"status": "ok"})


@never_cache
@require_GET
def ready(request):
    token = settings.HEALTH_CHECK_TOKEN
    if token and not constant_time_compare(request.headers.get("Authorization", ""), "Bearer "+token):
        return JsonResponse({"status": "not_found"}, status=404)
    checks = runtime_checks()
    ok = all(checks.values())
    return JsonResponse({"status": "ready" if ok else "unavailable"}, status=200 if ok else 503)


@login_required
@never_cache
@require_GET
def system_status(request):
    if staff_role(request.user) != CHIEF:
        raise PermissionDenied
    checks = runtime_checks()
    try:
        mail_queue = mail_delivery.problem_counts() if checks["database"] else None
    except DatabaseError:
        mail_queue = None
    return render(request, "operations/system_status.html", {
        "checks": checks, "ready": all(checks.values()), "backup": backup_status(),
        "mail_queue": mail_queue,
        "release_version": RELEASE_VERSION,
        "database": "PostgreSQL" if connection.vendor == "postgresql" else "SQLite",
        "shared_limiter": bool(ratelimit.redis_url()),
        "mfa_required": settings.STAFF_MFA_REQUIRED,
        "mfa_configured": mfa.configured(),
        "enrolled": StaffMFA.objects.filter(employee__is_staff=True, employee__is_active=True).count() if checks["database"] else None,
    })
