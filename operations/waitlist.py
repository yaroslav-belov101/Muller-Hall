from .member_auth import current
from .models import MemberVisit, MemberWait
"""Waitlist: no reservation until the guest explicitly converts a currently available slot."""
import json
from datetime import datetime, timedelta
from uuid import UUID

from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from .db_transactions import operational_write
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from . import public_views, request_common, ratelimit
from .booking import business_date
from .guest_mail import guest_email, digest_email
from .models import BookingNotice, ChangeLog, GuestRequest, WaitlistEntry
from .public_booking import Availability, parse_search
from .public_requests import submission_key, validated_form, submission_fingerprint
from .roles import staff_role, ADMIN, CHIEF
from .venue import policy

SALT = "muller.waitlist.v1"


def status_url(entry):
    token = signing.dumps({"key": str(entry.pk), "created": entry.created_at.isoformat()}, salt=SALT)
    return reverse("waitlist_status", args=[token])


def signed_entry(token, lock=False):
    try:
        data = signing.loads(token, salt=SALT, max_age=120 * 86400)
        qs = WaitlistEntry.objects.select_for_update() if lock else WaitlistEntry.objects.all()
        item = qs.get(pk=UUID(data["key"]))
        if item.created_at.isoformat() != data["created"] or item.created_at < timezone.now() - timedelta(days=120):
            raise ValueError()
        return item
    except (signing.BadSignature, WaitlistEntry.DoesNotExist, KeyError, TypeError, ValueError, AttributeError):
        raise Http404("Ссылка недействительна или устарела.") from None


def start_of(entry):
    return datetime.combine(entry.visit_date + timedelta(days=entry.visit_time.hour < 4), entry.visit_time)


def passed(entry, now=None):
    now = timezone.localtime(now) if now else timezone.localtime()
    return start_of(entry) <= now.replace(tzinfo=None)


def availability(entry, now=None):
    """Unavailable, review, available, or invalid (policy/schedule changed)."""
    try:
        search = parse_search(entry.service, entry.visit_date, entry.guests, entry.duration_minutes, now)
        return Availability(search, now).check_time(entry.visit_time)
    except (ValueError, OverflowError):
        return "invalid", None


def clear_contacts(entry):
    entry.name = entry.phone = entry.comment = entry.email = ""


def finish(entry, state):
    entry.status = state
    entry.available_at = None
    clear_contacts(entry)
    fields = ["status", "available_at", "name", "phone", "comment", "email"]
    if entry.mail_state == "retry":
        entry.mail_state = "cancelled"
        fields.append("mail_state")
    entry.save(update_fields=fields)


def response_page(request, item, token, error="", code=200):
    state = item.status
    current = None
    if state == WaitlistEntry.Status.WAITING:
        if passed(item):
            state = WaitlistEntry.Status.EXPIRED
        else:
            current, _ = availability(item)
    result = render(request, "public/waitlist_status.html", {
        "item": item, "state": state, "available": current == "available", "token": token,
        "error": error, "invalid": current == "invalid",
        "booking_url": public_views.status_url(item.booking) if item.booking_id else "",
    }, status=code)
    result["X-Robots-Tag"] = "noindex, nofollow"
    result["Referrer-Policy"] = "strict-origin"
    return result


@never_cache
@require_POST
def create(request):
    try:
        data = json.loads(request.body.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError()
    except (ValueError, UnicodeDecodeError, RecursionError):
        return JsonResponse({"error": "Некорректные данные."}, status=400)
    if str(data.get("hp_field", "")).strip():
        return JsonResponse({"ok": True, "waitlist": True}, status=201)
    if request_common.rate_limited(request):
        return JsonResponse({"error": "Слишком много заявок. Попробуйте позже."}, status=429)
    try:
        key = submission_key(data)
        if key is None:
            raise ValueError("Обновите страницу для отправки.")
        form = validated_form(data)
        email = guest_email(data.get("reminder_email"))
        fingerprint = digest_email(submission_fingerprint(form, "waitlist"), email)
        candidate = form.save(commit=False)
        if candidate.service not in ("table", "bowling", "billiards") or not candidate.visit_time:
            raise ValueError("Выберите услугу, дату и время.")
    except ValueError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    with operational_write():
        previous = WaitlistEntry.objects.filter(pk=key).first()
        if previous:
            if not constant_time_compare(previous.fingerprint, fingerprint) or previous.created_at < timezone.now() - timedelta(days=120):
                return JsonResponse({"error": "Данные повторной отправки отличаются.", "code": "idempotency_conflict"}, status=409)
            return JsonResponse({"ok": True, "waitlist": True, "status_url": status_url(previous), "replayed": True})
        try:
            search = parse_search(candidate.service, candidate.visit_date, candidate.guests, candidate.duration_minutes)
            state, _ = Availability(search).check_time(candidate.visit_time)
        except (ValueError, OverflowError) as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        if passed(candidate):
            return JsonResponse({"error": "Время посещения уже наступило."}, status=400)
        if state != "unavailable":
            return JsonResponse({"error": "Время больше не занято. Обновите расписание и отправьте обычную заявку.",
                                 "code": "slot_changed"}, status=409)
        item = WaitlistEntry.objects.create(key=key, fingerprint=fingerprint, service=candidate.service,
            visit_date=candidate.visit_date, visit_time=candidate.visit_time, guests=candidate.guests,
            duration_minutes=candidate.duration_minutes, name=candidate.name, phone=candidate.phone,
            comment=candidate.comment, email=email, consent_at=timezone.now())
        if member := current(request):
            MemberWait.objects.create(member=member, entry=item)
    return JsonResponse({"ok": True, "waitlist": True, "status_url": status_url(item), "replayed": False}, status=201)


@never_cache
@require_GET
def status(request, token):
    if ratelimit.hit(f"waitlist-status:{request_common.client_ip(request) or 'unknown'}", 60) > 60:
        return JsonResponse({"error": "Попробуйте через минуту."}, status=429)
    return response_page(request, signed_entry(token), token)


@never_cache
@require_POST
def cancel(request, token):
    with operational_write():
        entry = signed_entry(token, lock=True)
        if entry.status == WaitlistEntry.Status.WAITING:
            finish(entry, WaitlistEntry.Status.CANCELLED)
    return redirect("waitlist_status", token=token)


@never_cache
@require_POST
def convert(request, token):
    with operational_write():
        entry = signed_entry(token, lock=True)
        if entry.status == WaitlistEntry.Status.CONVERTED and entry.booking_id:
            return redirect(public_views.status_url(entry.booking))
        if entry.status != WaitlistEntry.Status.WAITING or passed(entry):
            return response_page(request, entry, token, "Запись больше не активна.", 409)
        state, table = availability(entry)
        if state != "available" or not table:
            return response_page(request, entry, token, "Время больше не свободно. Вы остаётесь в листе ожидания.", 409)
        booking = GuestRequest.objects.create(service=entry.service, visit_date=entry.visit_date,
            visit_time=entry.visit_time, guests=entry.guests, duration_minutes=entry.duration_minutes,
            name=entry.name, phone=entry.phone, comment=entry.comment, consent_at=entry.consent_at,
            reminder_email=entry.email, table=table, status=GuestRequest.Status.NEW)
        if owner := MemberWait.objects.filter(entry=entry).first():
            MemberVisit.objects.create(member=owner.member, visit=booking, notified=booking.status + "/")
        if policy().notice_new:
            BookingNotice.objects.get_or_create(request=booking, kind=BookingNotice.Kind.NEW)
        request_common.log_change(request, booking, ChangeLog.Action.CREATED, "Гость отправил заявку из листа ожидания")
        entry.booking = booking
        entry.status = WaitlistEntry.Status.CONVERTED
        entry.available_at = None
        clear_contacts(entry)
        entry.save(update_fields=["booking", "status", "available_at", "name", "phone", "comment", "email"])
    request_common.notify_staff_of_request(booking)
    return redirect(public_views.status_url(booking))


@login_required
@never_cache
@require_GET
def staff_queue(request):
    if staff_role(request.user) not in (ADMIN, CHIEF):
        raise PermissionDenied
    selected = request.GET.get("status", "waiting")
    if selected not in ("waiting", "converted", "cancelled", "expired", "all"):
        selected = "waiting"
    entries = WaitlistEntry.objects.all()
    if selected != "all":
        entries = entries.filter(status=selected)
    page = Paginator(entries.select_related("booking"), 30).get_page(request.GET.get("page"))
    for entry in page:
        entry.is_past = passed(entry)
    return render(request, "operations/waitlist.html", {"page": page, "selected": selected,
        "querystring": "status=" + selected})
