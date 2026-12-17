from .venue import policy, DAYS
import csv
import ipaddress
import json
from datetime import timedelta
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Count, F, Q
from django.http import Http404, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.dateparse import parse_date, parse_time
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST
from django.views.decorators.cache import never_cache

from . import ratelimit
from .menu_data import load_menu
from .public_booking import Availability, BOOKING_HORIZON, first_booking_day, parse_search
from .booking import (assigned_table_ids, booking_interval, business_date, conflict_message, describe_conflict,
                      occupied_tables, public_visit_error, strict_booking_error, table_conflicts)
from .hall_data import hall_snapshot_data, hall_version, selected_day
from .forms import GuestRequestForm, HallTableForm, StatusForm
from .public_requests import submission_mode, submission_key, validated_form, submission_fingerprint
from .models import BookingNotice, ChangeLog, DURATION_CHOICES, GuestRequest, HallTable, PublicSubmission
from .occupancy import sync_occupancy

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
        logging.getLogger(__name__).exception("Не удалось отправить уведомление о заявке #%s", item.pk)
        return False


# ---------- Публичный сайт ----------

@ensure_csrf_cookie
def public_home(request):
    now = timezone.localtime()
    config = policy()
    return render(request, "public/index.html", {
        "venue_hours": zip(DAYS, config.weekly),
        "online_enabled": config.online_enabled,
        "booking_min_date": business_date(now),
        "booking_default_date": first_booking_day(now),
        "booking_max_date": business_date(now) + timedelta(days=config.horizon),
        "booking_durations": DURATION_CHOICES,
    })


def public_privacy(request):
    operator = {
        "name": settings.OPERATOR_NAME, "address": settings.OPERATOR_ADDRESS,
        "email": settings.OPERATOR_EMAIL, "retention": settings.PRIVACY_RETENTION,
    }
    configured = all(operator[key] for key in ("name", "address", "email"))
    return render(request, "public/privacy.html", {"operator": operator, "configured": configured})


@never_cache
def public_menu(request):
    return render(request, "public/menu.html", {"menus": load_menu()["menus"]})


def public_sitemap(request):
    """Небольшая карта только публичных страниц; внутренние маршруты не индексируются."""
    urls = [request.build_absolute_uri(reverse(name)) for name in ("home", "menu", "privacy")]
    body = '<?xml version="1.0" encoding="UTF-8"?>\n'
    body += '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    body += "".join(f"<url><loc>{url}</loc></url>" for url in urls)
    body += "</urlset>"
    return HttpResponse(body, content_type="application/xml; charset=utf-8")


def public_robots(request):
    sitemap_url = request.build_absolute_uri(reverse("sitemap"))
    body = "User-agent: *\nAllow: /\nDisallow: /staff/\nDisallow: /django-admin/\nDisallow: /api/\n"
    body += f"Sitemap: {sitemap_url}\n"
    return HttpResponse(body, content_type="text/plain; charset=utf-8")


@never_cache
@require_GET
def public_availability(request):
    if ratelimit.hit(f"public-availability:{client_ip(request) or 'unknown'}", 60) > 60:
        return JsonResponse({"error": "Слишком много запросов. Попробуйте через минуту."}, status=429)
    try:
        search = parse_search(request.GET.get("service"), request.GET.get("date"),
                              request.GET.get("people"), request.GET.get("duration"))
    except ValueError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    slots = Availability(search).slots()
    alternatives = []
    if not any(slot['status'] == 'available' for slot in slots):
        from dataclasses import replace
        for offset in range(1, 4):
            day = search.day + timedelta(days=offset)
            if day > business_date(timezone.localtime()) + timedelta(days=policy().horizon):
                break
            for slot in Availability(replace(search, day=day)).slots():
                if slot['status'] == 'available':
                    alternatives.append({'date': day.isoformat(), **slot})
                    break
    return JsonResponse({'slots': slots, 'alternatives': alternatives})


STATUS_SALT = "muller.public-request-status.v1"


def status_url(item):
    token = signing.dumps({"id": item.pk, "created": item.created_at.isoformat()}, salt=STATUS_SALT)
    return reverse("public_request_status", args=[token])


def signed_request(token, lock=False):
    try:
        data = signing.loads(token, salt=STATUS_SALT, max_age=120 * 24 * 60 * 60)
        qs = GuestRequest.objects.select_for_update() if lock else GuestRequest.objects.all()
        item = qs.get(pk=data["id"], is_walkin=False, consent_at__isnull=False)
        if item.created_at.isoformat() != data["created"] or item.created_at < timezone.now() - timedelta(days=120):
            raise ValueError()
        return item
    except (signing.BadSignature, GuestRequest.DoesNotExist, KeyError, TypeError, ValueError):
        raise Http404("Ссылка недействительна или устарела.") from None


def can_guest_cancel(item, now=None):
    config = policy()
    if not config.cancel_enabled or item.status in ("completed", "cancelled") or item.shift_state or not item.visit_date:
        return False
    now = timezone.localtime(now) if now else timezone.localtime()
    interval = booking_interval(item)
    return interval[0] > now.replace(tzinfo=None) + timedelta(minutes=config.cancel_minutes) if interval else item.visit_date > (now + timedelta(minutes=config.cancel_minutes)).date()


def status_page(request, item, token, error="", code=200):
    from .guest_service import can_move
    response = render(request, "public/request_status.html", {
        "can_move": can_move(item),
        "item": item, "can_cancel": can_guest_cancel(item), "token": token,
        "error": error, "version": version_of(item)}, status=code)
    response["X-Robots-Tag"] = "noindex, nofollow"
    response["Referrer-Policy"] = "strict-origin"
    return response


@never_cache
@require_GET
def public_request_status(request, token):
    return status_page(request, signed_request(token), token)


@never_cache
@require_POST
def public_request_cancel(request, token):
    with transaction.atomic():
        item = signed_request(token, lock=True)
        if item.status == "cancelled":
            return redirect("public_request_status", token=token)
        if request.POST.get("confirm") != "yes" or request.POST.get("version") != version_of(item):
            return status_page(request, item, token, "Проверьте актуальные данные и подтвердите отмену.", 409)
        if not can_guest_cancel(item):
            return status_page(request, item, token, "Онлайн-отмена уже недоступна. Свяжитесь с администратором.", 409)
        previous = item.get_status_display()
        item.status = GuestRequest.Status.CANCELLED
        item.shift_state = ""
        item.save(update_fields=["status", "shift_state", "updated_at"])
        sync_occupancy(item)
        log_change(request, item, ChangeLog.Action.STATUS, "Гость отменил заявку по ссылке", {
            "Статус": {"было": previous, "стало": item.get_status_display()}})
        if policy().notice_cancel:
            notice, created = BookingNotice.objects.get_or_create(request=item, kind=BookingNotice.Kind.CANCEL)
            if not created:
                notice.read_by.clear()
                notice.created_at = timezone.now()
                notice.save(update_fields=["created_at"])
    return redirect("public_request_status", token=token)


@never_cache
@require_POST
def create_public_request(request):
    try:
        data = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return HttpResponseBadRequest("Некорректные данные")
    if not isinstance(data, dict):
        return HttpResponseBadRequest("Некорректные данные")

    # Скрытое поле-приманка: заполняют только боты. Отвечаем «успехом», но ничего не сохраняем.
    if str(data.get("hp_field", "")).strip():
        return JsonResponse({"ok": True, "message": "Заявка отправлена. Администратор свяжется с вами."}, status=201)

    if rate_limited(request):
        return JsonResponse({"ok": False, "error": "Слишком много заявок. Попробуйте позже или позвоните нам."}, status=429)

    try:
        mode = submission_mode(data)
        key = submission_key(data)
        form = validated_form(data)
        fingerprint = submission_fingerprint(form, mode) if key else None
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    with transaction.atomic():
        # SQLite IMMEDIATE serializes the availability check, receipt lookup and insert.
        if key:
            previous = PublicSubmission.objects.select_related("request").filter(pk=key).first()
            if previous:
                if not constant_time_compare(previous.fingerprint, fingerprint):
                    return JsonResponse({"ok": False, "code": "idempotency_conflict",
                                         "error": "Данные повторной отправки отличаются. Повторите отправку новой заявки."}, status=409)
                if previous.request.created_at < timezone.now() - timedelta(days=120):
                    return JsonResponse({"ok": False, "code": "idempotency_conflict",
                                         "error": "Срок повторной отправки истёк. Создайте новую заявку."}, status=409)
                return public_request_result(previous.request, previous.availability, replayed=True)

        item = form.save(commit=False)
        config = policy()
        if not config.online_enabled:
            return JsonResponse({"ok": False, "error": "Онлайн-бронирование временно отключено."}, status=400)
        error = public_visit_error(item.visit_date, item.visit_time, banquet=item.service == "banquet")
        if error:
            return JsonResponse({"ok": False, "error": error}, status=400)
        item.consent_at = timezone.now()
        availability = None
        if mode == "scheduled":
            try:
                search = parse_search(item.service, item.visit_date, item.guests, item.duration_minutes)
                availability, table = Availability(search).check_time(item.visit_time)
            except ValueError as exc:
                return JsonResponse({"ok": False, "error": str(exc)}, status=400)
            if availability == "unavailable":
                return JsonResponse({"ok": False, "code": "slot_unavailable",
                                     "error": "Это время уже занято. Выберите другой интервал."}, status=409)
            item.table = table
        item.save()
        if key:
            PublicSubmission.objects.create(key=key, request=item, fingerprint=fingerprint, availability=availability)
        if config.notice_new:
            BookingNotice.objects.get_or_create(request=item, kind=BookingNotice.Kind.NEW)
        log_change(request, item, ChangeLog.Action.CREATED, "Гость отправил новую заявку", {
            "Услуга": {"было": "—", "стало": item.get_service_display()},
            "Гость": {"было": "—", "стало": item.name},
        })
    notify_staff_of_request(item)
    return public_request_result(item, availability)


def public_request_result(item, availability, replayed=False):
    return JsonResponse({"ok": True, "message": "Заявка отправлена. Администратор свяжется с вами.",
                         "status_url": status_url(item), "availability": availability, "replayed": replayed},
                        status=200 if replayed else 201)


# ---------- Панель сотрудников ----------

PRESETS = [
    ("new", "Новые"), ("today", "Сегодня"), ("week", "7 дней"),
    ("unassigned", "Без ответственного"), ("banquets", "Банкеты"),
]
SORTS = {"created": "-created_at", "visit": None}
CLOSED = ["completed", "cancelled"]


def preset_filter(preset, today):
    """Q-условия для быстрых фильтров. Используются и для списка, и для счётчиков."""
    not_cancelled = ~Q(status=GuestRequest.Status.CANCELLED)
    return {
        "new": Q(status=GuestRequest.Status.NEW),
        "today": Q(visit_date=today) & not_cancelled,
        "week": Q(visit_date__gte=today, visit_date__lte=today + timedelta(days=6)) & not_cancelled,
        "unassigned": Q(assigned_to__isnull=True) & ~Q(status__in=CLOSED),
        "banquets": Q(service=GuestRequest.Service.BANQUET) & ~Q(status__in=CLOSED),
    }.get(preset)


def filtered_requests(request):
    """Единая фильтрация для списка и CSV-экспорта."""
    items = GuestRequest.objects.regular().select_related("assigned_to")
    status = request.GET.get("status", "")
    service = request.GET.get("service", "")
    query = request.GET.get("q", "").strip()
    def read_date(key):
        raw = request.GET.get(key, "")
        if not raw:
            return None
        day = parse_date(raw)
        if day is None:
            raise ValueError("Некорректная дата.")
        return day
    date_from = read_date("date_from")
    date_to = read_date("date_to")
    if date_from and date_to and date_from > date_to:
        raise ValueError("Начало периода позже его окончания.")
    preset = preset_filter(request.GET.get("preset", ""), business_date())
    if preset is not None:
        items = items.filter(preset)
    if status:
        items = items.filter(status=status)
    if service:
        items = items.filter(service=service)
    if date_from:
        items = items.filter(visit_date__gte=date_from)
    if date_to:
        items = items.filter(visit_date__lte=date_to)
    if query:
        items = items.filter(
            Q(name__icontains=query) | Q(phone__icontains=query)
            | Q(comment__icontains=query) | Q(staff_note__icontains=query)
        )
    return items


def greeting():
    hour = timezone.localtime().hour
    if 5 <= hour < 12:
        return "Доброе утро"
    if 12 <= hour < 18:
        return "Добрый день"
    if 18 <= hour < 23:
        return "Добрый вечер"
    return "Доброй ночи"


def redirect_back(request, fallback):
    target = request.META.get("HTTP_REFERER", "")
    if not url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        target = fallback
    return redirect(target)


@login_required
@never_cache
def dashboard(request):
    if not request.user.is_staff:
        raise PermissionDenied
    if not request.user.has_perm(VIEW_REQUESTS):
        if request.user.has_perm(VIEW_HALL):
            return redirect("hall")
        if request.user.has_perm("operations.view_menuitem"):
            return redirect("staff_menu")
        raise PermissionDenied("Назначьте сотруднику одну должность.")
    today = business_date()
    queryset = GuestRequest.objects.regular()
    context = {
        "greeting": greeting(),
        "today": today,
        "new_count": queryset.filter(status=GuestRequest.Status.NEW).count(),
        "today_count": queryset.filter(preset_filter("today", today)).count(),
        "upcoming_count": queryset.filter(visit_date__gte=today).exclude(status=GuestRequest.Status.CANCELLED).count(),
        "banquet_count": queryset.filter(service=GuestRequest.Service.BANQUET, status__in=["new", "confirmed", "in_progress"]).count(),
        "unassigned_count": queryset.filter(preset_filter("unassigned", today)).count(),
        "today_requests": queryset.filter(preset_filter("today", today)).select_related("assigned_to").order_by(F("visit_time").asc(nulls_last=True))[:15],
        "attention_requests": queryset.filter(status=GuestRequest.Status.NEW).select_related("assigned_to").order_by("created_at")[:6],
        "recent_changes": ChangeLog.objects.select_related("actor", "request")[:8] if request.user.has_perm(VIEW_LOG) else None,
    }
    return render(request, "operations/dashboard.html", context)


@staff_perm_required(VIEW_REQUESTS)
@never_cache
def request_list(request):
    today = business_date()
    try:
        items = filtered_requests(request)
    except ValueError:
        return HttpResponseBadRequest("Некорректный диапазон дат. Вернитесь к списку и исправьте фильтр.")
    if request.GET.get("sort") == "visit":
        items = items.order_by(F("visit_date").asc(nulls_last=True), F("visit_time").asc(nulls_last=True))
    else:
        items = items.order_by("-created_at")
    page = Paginator(items, 25).get_page(request.GET.get("page"))
    counts = GuestRequest.objects.regular().aggregate(**{
        key: Count("pk", filter=preset_filter(key, today)) for key, _ in PRESETS
    })
    query = request.GET.copy()
    query.pop("page", None)
    preset_query = request.GET.copy()
    preset_query.pop("page", None)
    preset_query.pop("preset", None)
    return render(request, "operations/request_list.html", {
        "page": page,
        "total": page.paginator.count,
        "presets": [(key, label, counts[key]) for key, label in PRESETS],
        "preset_filter": request.GET.get("preset", ""),
        "preset_query": preset_query.urlencode(),
        "querystring": query.urlencode(),
        "status_filter": request.GET.get("status", ""),
        "service_filter": request.GET.get("service", ""),
        "sort": request.GET.get("sort", "created"),
        "query": request.GET.get("q", "").strip(),
        "date_from": request.GET.get("date_from", ""),
        "date_to": request.GET.get("date_to", ""),
        "statuses": GuestRequest.Status.choices, "services": GuestRequest.Service.choices,
        "has_filters": any(request.GET.get(k) for k in ("q", "status", "service", "date_from", "date_to", "preset")),
    })


@staff_perm_required(EXPORT_REQUESTS)
@never_cache
def export_requests(request):
    try:
        items = filtered_requests(request).order_by("-created_at")
    except ValueError:
        return HttpResponseBadRequest("Некорректный диапазон дат. Исправьте фильтр перед выгрузкой.")
    response = HttpResponse(content_type="text/csv; charset=utf-8-sig")
    response["Content-Disposition"] = 'attachment; filename="muller-hall-requests.csv"'
    writer = csv.writer(response, delimiter=";")
    writer.writerow(["Номер", "Создана", "Гость", "Телефон", "Услуга", "Дата визита", "Время", "Гостей", "Статус", "Ответственный", "Комментарий", "Заметка сотрудника"])
    for item in items:
        writer.writerow([
            item.pk,
            timezone.localtime(item.created_at).strftime("%d.%m.%Y %H:%M"),
            csv_safe(item.name), csv_safe(item.phone),
            item.get_service_display(), item.visit_date or "", item.visit_time or "",
            item.guests, item.get_status_display(), csv_safe(item.assigned_to or ""),
            csv_safe(item.comment), csv_safe(item.staff_note),
        ])
    log_change(request, None, ChangeLog.Action.UPDATED, "Выгрузка списка заявок в CSV")
    return response


@staff_perm_required(VIEW_REQUESTS)
@never_cache
@require_GET
def new_count(request):
    """Лёгкий ответ для проверки новых заявок в панели (раз в минуту), вместо загрузки всей страницы."""
    return JsonResponse({"new": GuestRequest.objects.regular().filter(status=GuestRequest.Status.NEW).count(),
                         "notices": BookingNotice.objects.exclude(read_by=request.user).count()
                         if request.user.has_perm("operations.view_bookingnotice") else 0})


DETAIL_FIELDS = [
    ("service", "Услуга"), ("name", "Имя гостя"), ("phone", "Телефон"),
    ("visit_date", "Дата посещения"), ("visit_time", "Время"),
    ("guests", "Количество гостей"), ("duration_minutes", "Продолжительность"),
    ("event_type", "Повод"), ("table", "Стол / зона"), ("comment", "Комментарий гостя"),
    ("staff_note", "Внутренняя заметка"), ("status", "Статус"),
    ("assigned_to", "Ответственный"),
]


def version_of(item):
    """Метка версии заявки для защиты от одновременного редактирования."""
    return item.updated_at.isoformat()


def stale_action(request, item):
    version = request.POST.get("version")
    if version is not None and version != version_of(item):
        messages.error(request, "Заявка уже изменена другим сотрудником. Обновите данные и повторите действие.")
        return True
    return False


@staff_perm_required(VIEW_REQUESTS)
@never_cache
def request_detail(request, pk):
    can_change = request.user.has_perm(CHANGE_REQUESTS)
    if request.method == "POST" and not can_change:
        raise PermissionDenied("Редактирование заявок недоступно для вашей роли.")
    stale = None
    if request.method == "POST":
        with transaction.atomic():
            item = get_object_or_404(GuestRequest.objects.select_for_update(), pk=pk)
            if request.POST.get("version") != version_of(item):
                # Заявку успели изменить: ничего не сохраняем, показываем введённые данные и актуальную версию.
                last = item.change_logs.select_related("actor").first()
                stale = {"who": (last.actor.get_username() if last and last.actor else "другой сотрудник"),
                         "when": timezone.localtime(item.updated_at)}
                form = GuestRequestForm(request.POST, instance=GuestRequest.objects.get(pk=pk))
            else:
                before = GuestRequest.objects.get(pk=pk)
                form = GuestRequestForm(request.POST, instance=item)
                valid = form.is_valid()
                if (valid and item.table_id and before.shift_state and before.status not in CLOSED
                        and item.visit_date != before.visit_date):
                    form.add_error("visit_date", "Нельзя переносить дату фактически занятого стола. Сначала завершите обслуживание или снимите гостей со стола.")
                    valid = False
                if (valid and item.table_id and before.shift_state and before.status not in CLOSED
                        and item.table_id != before.table_id):
                    target_ids = assigned_table_ids(before) - {before.table_id} | {item.table_id}
                    if occupied_tables(target_ids, item.visit_date, exclude_pk=item.pk):
                        form.add_error("table", "Стол уже занят другими гостями.")
                        valid = False
                warning = None
                if valid and item.table_id and set(form.changed_data) & {"table", "visit_date", "visit_time", "duration_minutes"}:
                    target_ids = assigned_table_ids(before) - {before.table_id} | {item.table_id}
                    warning, blocked = manual_conflict(request, item, target_ids)
                    if blocked:
                        form.add_error("table", warning + " Подтвердите пересечение, если это намеренная рассадка.")
                        valid = False
                if valid:
                    saved = form.save(commit=False)
                    if not saved.table_id or not saved.visit_date:
                        saved.shift_state = ""
                    saved.save()
                    if not saved.table_id:
                        saved.extra_tables.clear()
                    else:
                        saved.extra_tables.remove(saved.table_id)
                    sync_occupancy(saved)
                    changes = changed_fields(before, saved, DETAIL_FIELDS)
                    if changes:
                        action = ChangeLog.Action.STATUS if "Статус" in changes else ChangeLog.Action.UPDATED
                        if "Ответственный" in changes and len(changes) == 1:
                            action = ChangeLog.Action.ASSIGNED
                        log_change(request, saved, action, f"Изменена заявка №{saved.pk}", changes)
                    conflict_override_log(request, saved, warning)
                    messages.success(request, "Изменения сохранены.")
                    return redirect("request_detail", pk=item.pk)
        item = GuestRequest.objects.select_related("assigned_to").get(pk=pk)
    else:
        item = get_object_or_404(GuestRequest.objects.select_related("assigned_to"), pk=pk)
        form = GuestRequestForm(instance=item)
    if not can_change:
        for field in form.fields.values():
            field.disabled = True
    conflicts = [{"url": reverse("request_detail", args=[c.request.pk]), "text": describe_conflict(c), "unknown": c.unknown_time}
                 for c in table_conflicts(item)]
    return render(request, "operations/request_detail.html", {
        "item": item, "form": form, "can_change": can_change, "stale": stale, "version": version_of(item),
        "conflicts": conflicts,
        "statuses": GuestRequest.Status.choices,
        "staff_users": form.fields["assigned_to"].queryset,
        "history": item.change_logs.select_related("actor")[:10],
        "guest_status_link": request.build_absolute_uri(status_url(item)) if item.consent_at and not item.is_walkin and item.created_at >= timezone.now() - timedelta(days=120) else "",
    })


@staff_perm_required(CHANGE_REQUESTS)
@require_POST
@transaction.atomic
def update_request_status(request, pk):
    item = get_object_or_404(GuestRequest.objects.select_for_update(), pk=pk)
    if stale_action(request, item):
        return redirect_back(request, reverse("request_list"))
    before = GuestRequest.objects.get(pk=pk)
    # Поля, которых нет в POST, остаются прежними.
    data = {
        "status": request.POST.get("status", item.status),
        "assigned_to": request.POST.get("assigned_to", item.assigned_to_id or ""),
    }
    form = StatusForm(data, instance=item)
    if form.is_valid():
        saved = form.save(commit=False)
        fields = [name for name in ("status", "assigned_to") if name in request.POST]
        warning = None
        if saved.status != before.status and saved.status not in CLOSED and (
                before.status in CLOSED or saved.status == GuestRequest.Status.CONFIRMED):
            warning, blocked = manual_conflict(request, saved)
            if blocked:
                messages.error(request, warning + " Подтвердите пересечение в карточке заявки.")
                return redirect("request_detail", pk=pk)
        if (saved.status in CLOSED or before.status in CLOSED) and saved.shift_state:
            saved.shift_state = ""
            fields.append("shift_state")
        if fields:
            saved.save(update_fields=[*fields, "updated_at"])
            sync_occupancy(saved)
        changes = changed_fields(before, saved, [("status", "Статус"), ("assigned_to", "Ответственный")])
        if changes:
            action = ChangeLog.Action.STATUS if "Статус" in changes else ChangeLog.Action.ASSIGNED
            log_change(request, saved, action, f"Обновлена заявка №{saved.pk}", changes)
        conflict_override_log(request, saved, warning)
        messages.success(request, "Статус и ответственный обновлены.")
    else:
        messages.error(request, "Не удалось обновить статус. Проверьте данные.")
    return redirect_back(request, reverse("request_list"))


@staff_perm_required(CHANGE_REQUESTS)
@require_POST
@transaction.atomic
def take_request(request, pk):
    """«Взять себе»: назначает текущего сотрудника, новая заявка переходит в статус «В работе»."""
    item = get_object_or_404(GuestRequest.objects.select_for_update(), pk=pk)
    before = GuestRequest.objects.get(pk=pk)
    if item.status in CLOSED:
        messages.error(request, "Закрытую заявку нельзя взять в работу.")
        return redirect_back(request, reverse("request_detail", args=[item.pk]))
    if item.assigned_to_id and item.assigned_to_id != request.user.pk:
        messages.error(request, f"Заявка уже у сотрудника {item.assigned_to}. Переназначить можно в карточке.")
        return redirect_back(request, reverse("request_detail", args=[item.pk]))
    item.assigned_to = request.user
    if item.status == GuestRequest.Status.NEW:
        item.status = GuestRequest.Status.IN_PROGRESS
    item.save(update_fields=["status", "assigned_to", "updated_at"])
    changes = changed_fields(before, item, [("status", "Статус"), ("assigned_to", "Ответственный")])
    if changes:
        action = ChangeLog.Action.STATUS if "Статус" in changes else ChangeLog.Action.ASSIGNED
        log_change(request, item, action, f"Заявку №{item.pk} взял в работу {request.user.get_username()}", changes)
    messages.success(request, f"Заявка №{item.pk} закреплена за вами.")
    return redirect_back(request, reverse("request_detail", args=[item.pk]))


@staff_perm_required(VIEW_LOG)
@never_cache
def change_log(request):
    entries = ChangeLog.objects.select_related("actor", "request")
    query = request.GET.get("q", "").strip()
    action = request.GET.get("action", "")
    if query:
        entries = entries.filter(Q(summary__icontains=query) | Q(actor__username__icontains=query) | Q(request__name__icontains=query))
    if action:
        entries = entries.filter(action=action)
    page = Paginator(entries, 50).get_page(request.GET.get("page"))
    qs = request.GET.copy()
    qs.pop("page", None)
    return render(request, "operations/change_log.html", {
        "page": page, "total": page.paginator.count, "querystring": qs.urlencode(),
        "query": query, "action_filter": action, "actions": ChangeLog.Action.choices,
    })


# ---------- Схема зала ----------

@staff_perm_required(VIEW_HALL)
@require_GET
@never_cache
def hall(request):
    now = timezone.localtime()
    day = selected_day(request, business_date(now))
    data = hall_snapshot_data(request, day, now)
    return render(request, "operations/hall.html", {
        "hall_data": data, "day": day, "is_today": data["isToday"],
        "prev_day": day - timedelta(days=1), "next_day": day + timedelta(days=1),
        "booked_count": len(data["bookings"]), "unassigned_count": len(data["unassigned"]),
    })


@staff_perm_required(VIEW_HALL)
@require_GET
@never_cache
def hall_snapshot(request):
    """JSON только для сотрудников; не кэшируется, так как содержит данные заявок."""
    now = timezone.localtime()
    day = selected_day(request, business_date(now))
    return JsonResponse(hall_snapshot_data(request, day, now))


class HallSaveError(Exception):
    pass


@staff_perm_required(CHANGE_HALL)
@require_POST
def hall_save(request):
    """Сохраняет схему целиком одной транзакцией: либо всё, либо ничего."""
    try:
        payload = json.loads(request.body.decode("utf-8"))
        rows, deleted = payload["tables"], payload.get("deleted", [])
        if not isinstance(rows, list) or not isinstance(deleted, list) or len(rows) > 300 or len(deleted) > 300:
            raise ValueError
    except (ValueError, KeyError, TypeError, UnicodeDecodeError, RecursionError):
        return JsonResponse({"ok": False, "error": "Некорректные данные."}, status=400)

    created = changed = removed = 0
    try:
        with transaction.atomic():
            version = payload.get("version")
            if version != hall_version(HallTable.objects.all()):
                return JsonResponse({"ok": False, "error": "Схема уже изменена другим сотрудником. Обновите страницу."}, status=409)
            if any(type(pk) is not int or safe_pk(pk) is None for pk in deleted):
                raise HallSaveError("Некорректный идентификатор объекта.")
            seen = set()
            for pk in deleted:
                table = HallTable.objects.filter(pk=pk).first()
                if table is None:
                    continue
                if GuestRequest.objects.filter(Q(table=table) | Q(extra_tables=table)).exclude(status__in=CLOSED).exists():
                    raise HallSaveError(f"«{table.label}» используется в активных заявках. Скройте объект вместо удаления.")
                table.delete()
                removed += 1
            for raw in rows:
                if not isinstance(raw, dict):
                    raise HallSaveError("Некорректные данные.")
                pk = raw.get("id")
                instance = None
                if pk is not None and type(pk) is not int:
                    raise HallSaveError("Некорректный идентификатор объекта.")
                if type(pk) is int:
                    if safe_pk(pk) is None or pk in seen:
                        raise HallSaveError("Некорректный или повторный идентификатор объекта.")
                    seen.add(pk)
                    instance = HallTable.objects.filter(pk=pk).first()
                    if instance is None:
                        raise HallSaveError("Схема устарела: обновите страницу и повторите.")
                # Старые клиенты редактора не передают новое поле: сохраняем имеющуюся настройку.
                if "online_service" not in raw and instance is not None:
                    raw = {**raw, "online_service": instance.online_service}
                form = HallTableForm(raw, instance=instance)
                if not form.is_valid():
                    errors = "; ".join(e for errs in form.errors.values() for e in errs)
                    raise HallSaveError(f"«{raw.get('label') or 'Без названия'}»: {errors}")
                if instance is None:
                    form.save()
                    created += 1
                elif form.has_changed():
                    form.save()
                    changed += 1
            if created or changed or removed:
                log_change(request, None, ChangeLog.Action.UPDATED,
                           f"Изменена схема зала: добавлено {created}, изменено {changed}, удалено {removed}")
    except HallSaveError as error:
        return JsonResponse({"ok": False, "error": str(error)}, status=400)

    return JsonResponse({"ok": True, "created": created, "changed": changed, "removed": removed})


@staff_perm_required(CHANGE_REQUESTS)
@require_POST
@transaction.atomic
def set_request_table(request, pk):
    """Назначает заявке стол/зону (пустое значение — снять со стола)."""
    item = get_object_or_404(GuestRequest.objects.select_for_update(), pk=pk)
    if stale_action(request, item):
        return redirect_back(request, reverse("hall"))
    before = GuestRequest.objects.get(pk=pk)
    if item.status in CLOSED:
        messages.error(request, "Закрытую заявку нельзя рассаживать. Сначала измените статус в карточке.")
        return redirect_back(request, reverse("hall"))
    raw = request.POST.get("table", "")
    table = None
    if raw:
        table = HallTable.objects.filter(
            pk=safe_pk(raw), is_active=True,
            kind__in=[HallTable.Kind.TABLE, HallTable.Kind.ZONE]).first()
        if table is None:
            messages.error(request, "Такой стол выбрать нельзя.")
            return redirect_back(request, reverse("hall"))
    if table and item.shift_state and item.status not in CLOSED:
        target_ids = assigned_table_ids(item) - {item.table_id} | {table.pk}
        if occupied_tables(target_ids, item.visit_date, exclude_pk=item.pk):
            messages.error(request, "Нельзя пересадить гостей за фактически занятый стол.")
            return redirect_back(request, reverse("hall"))
    warning = None
    if table and table.pk != item.table_id:
        target_ids = assigned_table_ids(item) - {item.table_id} | {table.pk}
        warning, blocked = manual_conflict(request, item, target_ids)
        if blocked:
            messages.error(request, warning + " Подтвердите пересечение и повторите действие.")
            return redirect_back(request, reverse("hall"))
    item.table = table
    if table is None:
        item.extra_tables.clear()
        item.shift_state = ""
    else:
        item.extra_tables.remove(table)
    item.save(update_fields=["table", "shift_state", "updated_at"])
    sync_occupancy(item)
    changes = changed_fields(before, item, [("table", "Стол / зона")])
    if changes:
        log_change(request, item, ChangeLog.Action.UPDATED, f"Заявка №{item.pk}: изменён стол", changes)
    if table:
        messages.success(request, f"Заявка №{item.pk} размещена: {table.label}.")
        if warning:
            conflict_override_log(request, item, warning)
            messages.warning(request, warning)
    else:
        messages.success(request, f"Заявка №{item.pk} снята со стола.")
    return redirect_back(request, reverse("hall"))


@staff_perm_required(CHANGE_REQUESTS)
@never_cache
def request_new(request):
    """Создание подтверждённой брони сотрудником; можно открыть прямо с выбранного стола."""
    initial = {"service": "table", "guests": 2}
    if request.method == "GET":
        try:
            requested_date = parse_date(request.GET.get("date", ""))
        except ValueError:
            requested_date = None
        try:
            requested_time = parse_time(request.GET.get("time", ""))
        except ValueError:
            requested_time = None
        table_id = request.GET.get("table", "")
        guests = request.GET.get("guests", "")
        duration = request.GET.get("duration", "")
        if guests.isascii() and guests.isdigit() and len(guests) <= 3 and 1 <= int(guests) <= 300:
            initial["guests"] = int(guests)
        if duration.isascii() and duration.isdigit() and len(duration) <= 3 and int(duration) in dict(DURATION_CHOICES):
            initial["duration_minutes"] = int(duration)
        if requested_date:
            initial["visit_date"] = requested_date
        if requested_time:
            initial["visit_time"] = requested_time
        if table_id.isascii() and table_id.isdigit() and len(table_id) <= 18:
            table = HallTable.objects.filter(pk=int(table_id), is_active=True,
                                             kind__in=[HallTable.Kind.TABLE, HallTable.Kind.ZONE]).first()
            if table:
                initial["table"] = table
    form = GuestRequestForm(request.POST if request.method == "POST" else None, initial=initial)
    if request.method == "POST":
        with transaction.atomic():
            if form.is_valid():
                item = form.save(commit=False)
                item.status = GuestRequest.Status.CONFIRMED
                if request.GET.get("free") == "1":
                    error = strict_booking_error(item)
                    if error:
                        form.add_error("table", error)
                        return render(request, "operations/request_new.html", {"form": form, "free_mode": True})
                warning, blocked = manual_conflict(request, item)
                if blocked:
                    form.add_error("table", warning + " Подтвердите пересечение, если это намеренная рассадка.")
                    return render(request, "operations/request_new.html", {"form": form, "free_mode": False})
                item.save()
                log_change(request, item, ChangeLog.Action.CREATED, f"Сотрудник добавил бронь №{item.pk}")
                conflict_override_log(request, item, warning)
                messages.success(request, f"Бронь №{item.pk} создана и подтверждена.")
                if warning:
                    messages.warning(request, warning + " Проверьте рассадку перед подтверждением гостю.")
                return redirect("request_detail", pk=item.pk)
    return render(request, "operations/request_new.html", {"form": form, "free_mode": request.GET.get("free") == "1"})


@staff_perm_required(SERVE_HALL)
@require_POST
@transaction.atomic
def hall_seat(request):
    """Действия смены: гость без брони, состояние стола, объединение столов."""
    post = request.POST
    action = post.get("action")
    full_access = request.user.has_perm(CHANGE_REQUESTS)
    if not full_access and action not in ("wait", "seated", "bill", "free"):
        raise PermissionDenied("Официант может только обслуживать назначенный стол.")
    back = redirect_back(request, reverse("hall"))
    table = None
    if safe_pk(post.get("table")):
        table = HallTable.objects.filter(pk=safe_pk(post["table"]), is_active=True,
                                         kind__in=[HallTable.Kind.TABLE, HallTable.Kind.ZONE]).first()
    now = timezone.localtime()

    if action == "walkin":
        guests = post.get("guests", "")
        busy = table and occupied_tables({table.pk}, business_date(now))
        if not table or busy or not guests.isascii() or not guests.isdigit() or len(guests) > 3 or not 1 <= int(guests) <= 300:
            messages.error(request, "Не удалось посадить гостей: проверьте, свободен ли стол, и число людей.")
            return back
        item = GuestRequest(
            service="table", name="Гость без брони", phone="", is_walkin=True, visit_date=business_date(now),
            visit_time=now.time().replace(second=0, microsecond=0), guests=int(guests), table=table,
            status=GuestRequest.Status.CONFIRMED, shift_state="seated", assigned_to=request.user)
        warning, blocked = manual_conflict(request, item)
        if blocked:
            messages.error(request, warning + " Подтвердите пересечение и повторите посадку.")
            return back
        item.save()
        sync_occupancy(item)
        log_change(request, item, ChangeLog.Action.CREATED, f"Гости без брони за столом «{table.label}»")
        conflict_override_log(request, item, warning)
        if warning:
            messages.warning(request, warning + " Проверьте, успеют ли гости освободить стол.")
        return back

    pk = post.get("request", "")
    item = get_object_or_404(GuestRequest.objects.select_for_update(), pk=safe_pk(pk))
    if not full_access:
        from .models import ShiftTable
        assigned = set(ShiftTable.objects.filter(shift__employee=request.user, shift__ended_at__isnull=True, active=True).values_list("table_id", flat=True))
        if not assigned_table_ids(item).issubset(assigned):
            raise PermissionDenied("Стол не закреплён за вашей открытой сменой.")
        if (item.visit_date != business_date(now) or (item.status != "confirmed" and not (item.status == "in_progress" and item.shift_state in ("seated", "bill")))
                or not item.table_id or not item.table.is_active):
            raise PermissionDenied("Разрешено обслуживание подтверждённых броней текущей смены.")
        if action in ("wait", "bill", "free") and item.shift_state not in ("seated", "bill"):
            raise PermissionDenied("Сначала отметьте приход гостей.")
        if post.get("version") != version_of(item):
            messages.error(request, "Запись изменена. Обновите схему зала.")
            return back
    if stale_action(request, item):
        return back
    if item.status in CLOSED or not item.table_id:
        messages.error(request, "Заявка закрыта или не размещена за столом.")
        return back
    if action == "join" and table and item.table_id and table.pk != item.table_id:
        if item.extra_tables.filter(pk=table.pk).exists():
            item.extra_tables.remove(table)
            summary = f"Заявка №{item.pk}: отсоединён стол «{table.label}»"
        else:
            if item.shift_state and occupied_tables({table.pk}, item.visit_date, exclude_pk=item.pk):
                messages.error(request, "Нельзя присоединить фактически занятый стол.")
                return back
            warning, blocked = manual_conflict(request, item, assigned_table_ids(item) | {table.pk})
            if blocked:
                messages.error(request, warning + " Подтвердите пересечение и повторите действие.")
                return back
            item.extra_tables.add(table)
            summary = f"Заявка №{item.pk}: присоединён стол «{table.label}»"
            if warning:
                conflict_override_log(request, item, warning)
                messages.warning(request, warning)
        item.save(update_fields=["updated_at"])
    elif action in ("wait", "seated", "bill", "free"):
        if item.visit_date != business_date(now):
            messages.error(request, "Обслуживать стол можно только в текущую смену.")
            return back
        if action in ("seated", "bill") and occupied_tables(assigned_table_ids(item), item.visit_date, exclude_pk=item.pk):
            messages.error(request, "Стол уже занят другими гостями. Сначала освободите или измените стол.")
            return back
        item.shift_state = action if action in ("seated", "bill") else ""
        if action == "free":
            item.status = GuestRequest.Status.COMPLETED
        elif item.status in ("new", "completed"):
            item.status = GuestRequest.Status.CONFIRMED
        item.save(update_fields=["shift_state", "status", "updated_at"])
        label = {"wait": "ждём", "seated": "гости пришли", "bill": "счёт", "free": "стол свободен"}[action]
        summary = f"Заявка №{item.pk}: {label}"
    else:
        messages.error(request, "Действие не выполнено.")
        return back
    sync_occupancy(item)
    log_change(request, item, ChangeLog.Action.UPDATED, summary)
    return back
