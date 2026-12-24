from .member_auth import current
from .models import MemberVisit
from .member_places import choices
from django.utils.crypto import salted_hmac
"""Public pages, availability and signed booking workflow."""
from .venue import policy, DAYS
import json
import uuid
from datetime import timedelta
from django.conf import settings
from django.core import signing
from .db_transactions import operational_write
from django.http import Http404, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.dateparse import parse_time
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST
from django.views.decorators.cache import never_cache
from . import ratelimit
from .menu_data import load_menu
from .public_booking import Availability, first_booking_day, parse_search, availability_options
from .guest_mail import guest_email, digest_email, mail_enabled
from .booking import booking_interval, business_date, public_visit_error
from .public_requests import submission_mode, submission_key, validated_form, submission_fingerprint
from .models import BookingNotice, ChangeLog, DURATION_CHOICES, GuestRequest, PublicSubmission
from .occupancy import sync_occupancy
from .request_common import client_ip, log_change, rate_limited, notify_staff_of_request, version_of


@never_cache
@ensure_csrf_cookie
def public_home(request):
    now = timezone.localtime()
    config = policy()
    return render(request, "public/index.html", {
        "member": current(request), "venue_hours": zip(DAYS, config.weekly),
        "online_enabled": config.online_enabled,
        "booking_min_date": business_date(now),
        "booking_default_date": first_booking_day(now, config),
        "booking_max_date": business_date(now) + timedelta(days=config.horizon),
        "booking_durations": DURATION_CHOICES,
        "guest_mail_enabled": mail_enabled(),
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
    member = current(request)
    from .models import ServiceOrderLine
    from .menu_operations import PUBLISHED, EFFECTIVE_STOP
    from django.db.models import Sum
    from .models import MenuItem
    from datetime import timedelta
    available = MenuItem.objects.filter(PUBLISHED,price__isnull=False).exclude(EFFECTIVE_STOP)
    sold = ServiceOrderLine.objects.filter(state="served", order__state="closed",
        sent_at__gte=timezone.now()-timedelta(days=30),menu_item_id__in=available.values("pk"))
    popular = list(sold.values("menu_item_id").annotate(n=Sum("quantity")).order_by("-n","menu_item_id")[:6])
    by_id = available.in_bulk([r["menu_item_id"] for r in popular])
    picks = [by_id[r["menu_item_id"]] for r in popular if r["menu_item_id"] in by_id]
    suggestions = []
    if member and member.basket:
        in_cart = available.filter(pk__in=member.basket)
        pairs = sold.filter(order_id__in=sold.filter(menu_item_id__in=in_cart.values("pk")).values("order_id")).exclude(menu_item_id__in=member.basket)
        ids = list(pairs.values("menu_item_id").annotate(n=Sum("quantity")).order_by("-n").values_list("menu_item_id", flat=True)[:3])
        suggestions = list(available.filter(pk__in=ids)) if ids else list(available.exclude(section_id__in=in_cart.values("section_id")).order_by("pk")[:3])
    return render(request, "public/menu.html", {"popular":picks, "suggestions":suggestions, "member": member, "favorites": set(member.favorites.values_list("pk", flat=True)) if member else set(), "menus": load_menu()["menus"]})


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
    try:
        raw = request.GET.get("preferred", "")
        preferred = parse_time(raw) if raw else None
        if raw and preferred is None:
            raise ValueError("Укажите корректное время.")
        return JsonResponse(availability_options(search, preferred=preferred))
    except (ValueError, OverflowError) as exc:
        return JsonResponse({"error": str(exc)}, status=400)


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
    from .service_orders import has_open_order
    if has_open_order(item.pk):
        return False
    now = timezone.localtime(now) if now else timezone.localtime()
    interval = booking_interval(item)
    return interval[0] > now.replace(tzinfo=None) + timedelta(minutes=config.cancel_minutes) if interval else item.visit_date > (now + timedelta(minutes=config.cancel_minutes)).date()


def status_page(request, item, token, error="", code=200):
    from .guest_service import can_move, reminder_context
    response = render(request, "public/request_status.html", {
        "can_move": can_move(item),
        "item": item, "can_cancel": can_guest_cancel(item), "token": token,
        "error": error, "version": version_of(item), **reminder_context(item)}, status=code)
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
    with operational_write():
        item = signed_request(token, lock=True)
        if item.status == "cancelled":
            return redirect("public_request_status", token=token)
        if request.POST.get("confirm") != "yes" or request.POST.get("version") != version_of(item):
            return status_page(request, item, token, "Проверьте актуальные данные и подтвердите отмену.", 409)
        if not can_guest_cancel(item):
            return status_page(request, item, token, "Онлайн-отмена уже недоступна. Свяжитесь с администратором.", 409)
        previous = item.get_status_display()
        item.status = GuestRequest.Status.CANCELLED
        item.cancellation_reason = GuestRequest.CancellationReason.GUEST
        item.shift_state = ""
        item.save(update_fields=["status", "cancellation_reason", "shift_state", "updated_at"])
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
        member = current(request)
        place = data.get("place", "")
        if not isinstance(place, str) or len(place) > 40:
            raise ValueError("Проверьте выбор места.")
        mode = submission_mode(data)
        key = submission_key(data)
        form = validated_form(data)
        extra = data.get("extra_service", "")
        extra_form = None
        if not isinstance(extra, str):
            raise ValueError("Проверьте дополнительную услугу.")
        if extra:
            if not member or not key or mode != "scheduled" or extra == data.get("service") or extra not in ("table","bowling","billiards"):
                raise ValueError("Войдите в кабинет и выберите другую услугу.")
            extra_form = validated_form({**data, "service": extra, "time": data.get("extra_time")})
        email = guest_email(data.get("reminder_email"))
        fingerprint = digest_email(submission_fingerprint(form, mode), email) if key else None
        if extra_form:
            fingerprint = salted_hmac("member.bundle", fingerprint + submission_fingerprint(extra_form, mode), algorithm="sha256").hexdigest()
        if key and (place or member):
            fingerprint = salted_hmac("member.place", str([fingerprint, place, member.pk if member else None]), algorithm="sha256").hexdigest()
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    with operational_write():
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
        error = public_visit_error(item.visit_date, item.visit_time, banquet=item.service == "banquet",
                                   duration_minutes=item.effective_duration, horizon=config.horizon)
        if error:
            return JsonResponse({"ok": False, "error": error}, status=400)
        item.consent_at = timezone.now()
        item.reminder_email = email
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
            if place:
                table = next((t for t, free in choices(search, item.visit_time) if free and t.label == place), None)
                if not table:
                    return JsonResponse({"ok": False, "code": "slot_unavailable", "error": "Место недоступно. Обновите выбор."}, status=409)
            item.table = table
        second = None
        if extra_form:
            second = extra_form.save(commit=False)
            try:
                error = public_visit_error(second.visit_date, second.visit_time,
                                           duration_minutes=second.effective_duration, horizon=config.horizon)
                if error:
                    raise ValueError(error)
                query = parse_search(second.service, second.visit_date, second.guests, second.duration_minutes)
                state, second.table = Availability(query).check_time(second.visit_time)
                if state == "unavailable":
                    raise ValueError("Дополнительная услуга занята. Выберите другое время.")
            except ValueError as exc:
                return JsonResponse({"ok": False, "error": str(exc)}, status=400)
            item.bundle = second.bundle = uuid.uuid4()
            second.reminder_email = email
            second.consent_at = item.consent_at
            second.save()
            MemberVisit.objects.create(member=member, visit=second, notified="new/")
            if config.notice_new:
                BookingNotice.objects.get_or_create(request=second, kind=BookingNotice.Kind.NEW)
            log_change(request, second, ChangeLog.Action.CREATED, "Дополнительная услуга в совместной заявке")
        item.save()
        if member:
            MemberVisit.objects.create(member=member, visit=item, notified=item.status + "/")
        if key:
            PublicSubmission.objects.create(key=key, request=item, fingerprint=fingerprint, availability=availability)
        if config.notice_new:
            BookingNotice.objects.get_or_create(request=item, kind=BookingNotice.Kind.NEW)
        log_change(request, item, ChangeLog.Action.CREATED, "Гость отправил новую заявку", {
            "Услуга": {"было": "—", "стало": item.get_service_display()},
            "Гость": {"было": "—", "стало": item.name},
        })
    if not member:
        request.session["recent_guest_visit"] = [item.pk, item.created_at.isoformat()]
    notify_staff_of_request(item)
    if second:
        notify_staff_of_request(second)
    return public_request_result(item, availability)


def public_request_result(item, availability, replayed=False):
    return JsonResponse({"ok": True, "message": "Заявка отправлена. Администратор свяжется с вами.",
                         "status_url": status_url(item), "availability": availability, "replayed": replayed},
                        status=200 if replayed else 201)
