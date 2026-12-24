"""Shared request helpers, authorization, auditing and version checks."""
import ipaddress
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.mail import send_mail
from django.shortcuts import redirect
from django.utils.http import url_has_allowed_host_and_scheme
from . import ratelimit
from .booking import conflict_message, table_conflicts
from .models import ChangeLog
from .venue import policy


CSV_FORMULA_PREFIXES = ("=", "+", "-", "@")
VIEW_REQUESTS = "operations.view_guestrequest"
CHANGE_REQUESTS = "operations.change_guestrequest"
EXPORT_REQUESTS = "operations.export_guestrequest"
VIEW_LOG = "operations.view_changelog"
VIEW_HALL = "operations.view_halltable"
CHANGE_HALL = "operations.change_halltable"
SERVE_HALL = "operations.serve_hall"


def safe_pk(raw):
    """Only numeric positive primary keys within SQLite's signed 64-bit range."""
    if type(raw) is str and raw.isascii() and raw.isdigit() and len(raw) <= 19:
        raw = int(raw)
    return raw if type(raw) is int and 0 < raw <= 2**63 - 1 else None


def manual_conflict(request, item, table_ids=None):
    """Shared policy for manual assignment; confirmation never permits double seating."""
    warning = conflict_message(item, table_conflicts(item, table_ids))
    confirmed = request.POST.get("confirm_conflict") == "1"
    return warning, bool(warning and not confirmed)


def conflict_override_log(request, item, warning):
    if warning:
        log_change(request, item, ChangeLog.Action.UPDATED,
                   f"Заявка №{item.pk}: сотрудник подтвердил размещение с пересечением")


def staff_perm_required(perm):
    """Доступ только сотрудникам (is_staff) с нужным правом. Суперпользователь проходит всегда."""
    def decorator(view):
        @login_required
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if not request.user.is_staff or not request.user.has_perm(perm):
                raise PermissionDenied("У вашей учётной записи нет доступа к этому разделу. Обратитесь к администратору.")
            return view(request, *args, **kwargs)
        return wrapped
    return decorator


def client_ip(request):
    """IP клиента. X-Forwarded-For учитывается только при DJANGO_TRUST_PROXY_HEADERS=True
    и берётся последняя запись — ту, что добавил наш прокси (левые записи подделываются клиентом)."""
    candidate = request.META.get("REMOTE_ADDR", "")
    if getattr(settings, "TRUST_PROXY_HEADERS", False):
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if forwarded:
            candidate = forwarded.split(",")[-1].strip()
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def log_change(request, item, action, summary, changes=None):
    ChangeLog.objects.create(
        request=item,
        actor=request.user if request.user.is_authenticated else None,
        action=action,
        summary=summary,
        changes=changes or {},
        ip_address=client_ip(request),
    )


def changed_fields(before, after, fields):
    result = {}
    for field, label in fields:
        old, new = getattr(before, field), getattr(after, field)
        if old != new:
            if field == "assigned_to":
                old = str(before.assigned_to or "Не назначен")
                new = str(after.assigned_to or "Не назначен")
            elif field == "status":
                old = before.get_status_display()
                new = after.get_status_display()
            elif field == "service":
                old = before.get_service_display()
                new = after.get_service_display()
            else:
                old, new = str(old or "—"), str(new or "—")
            result[label] = {"было": old, "стало": new}
    return result


def rate_limited(request):
    ip = client_ip(request) or "unknown"
    return ratelimit.hit(f"public-request:{ip}", settings.PUBLIC_REQUEST_WINDOW) > settings.PUBLIC_REQUEST_LIMIT


def csv_safe(value):
    """Защита от formula injection: ячейки с текстом гостя не должны выполняться как формулы в Excel."""
    text = "" if value is None else str(value)
    if text.startswith(("\t", "\r", "\n")) or text.lstrip().startswith(CSV_FORMULA_PREFIXES):
        return "'" + text
    return text


def notify_staff_of_request(item):
    """Письмо администратору о новой заявке; отсутствие SMTP не мешает приёму заявок."""
    if not policy().email_enabled:
        return False
    recipient = getattr(settings, "REQUEST_NOTIFICATION_EMAIL", "").strip()
    if not recipient:
        return False
    date_text = item.visit_date.strftime("%d.%m.%Y") if item.visit_date else "не указана"
    time_text = item.visit_time.strftime("%H:%M") if item.visit_time else "не указано"
    subject = f"Muller Hall: новая заявка #{item.pk} — {item.get_service_display()}"
    body = (
        f"Новая заявка #{item.pk}\n\n"
        f"Услуга: {item.get_service_display()}\n"
        f"Гость: {item.name}\nТелефон: {item.phone}\n"
        f"Дата: {date_text}\nВремя: {time_text}\n"
        f"Гостей: {item.guests}\n"
        f"Продолжительность: {item.get_duration_minutes_display() if item.duration_minutes else 'не указана'}\n"
        f"Комментарий: {item.comment or '—'}\n\n"
        "Заявка ожидает обработки в панели сотрудников Muller Hall."
    )
    try:
        return bool(send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [recipient], fail_silently=False))
    except Exception:
        # Сбой почты не должен приводить к потере уже сохранённой заявки. Ошибка попадёт в серверный лог.
        import logging
        logging.getLogger("muller.runtime").error("staff_notification_failed")
        return False


def redirect_back(request, fallback):
    target = request.META.get("HTTP_REFERER", "")
    if not url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        target = fallback
    return redirect(target)


def version_of(item):
    """Метка версии заявки для защиты от одновременного редактирования."""
    return item.updated_at.isoformat()


def stale_action(request, item):
    version = request.POST.get("version")
    if version is not None and version != version_of(item):
        messages.error(request, "Заявка уже изменена другим сотрудником. Обновите данные и повторите действие.")
        return True
    return False
