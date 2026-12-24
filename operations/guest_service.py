"""Guest self-service; signed links, no external calendar dependencies."""
from datetime import timezone as utc_timezone, timedelta
from .db_transactions import operational_write
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.utils import timezone
from django.utils.dateparse import parse_time
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST
from . import public_views, request_common
from .booking import booking_interval, business_date
from .models import BookingNotice, ChangeLog
from .public_booking import Availability, parse_search, availability_options
from .guest_mail import guest_email, mail_enabled
from . import ratelimit
from .venue import policy


def can_move(item):
    return policy().online_enabled and public_views.can_guest_cancel(item) and item.service in ('table', 'bowling', 'billiards') and not item.extra_tables.exists()


@never_cache
@require_POST
def reschedule(request, token):
    with operational_write():
        item = public_views.signed_request(token, lock=True)
        if not can_move(item) or request.POST.get('version') != request_common.version_of(item):
            return public_views.status_page(request, item, token, 'Перенос недоступен или заявка изменилась.', 409)
        try:
            search = parse_search(item.service, request.POST.get('date'), item.guests, item.effective_duration)
            time = parse_time(request.POST.get('time', ''))
            if time is None:
                raise ValueError('Укажите время.')
            availability = Availability(search, exclude_request_id=item.pk)
            state, table = availability.check_time(time)
            if state != 'available':
                raise ValueError('Интервал недоступен. Выберите другое время.')
        except (ValueError, OverflowError) as exc:
            return public_views.status_page(request, item, token, str(exc), 409)
        if item.visit_date == search.day and item.visit_time == time:
            return redirect('public_request_status', token=token)
        old = f'{item.visit_date} {item.visit_time}'
        item.visit_date, item.visit_time, item.table = search.day, time, table
        item.status = 'new'
        item.save(update_fields=['visit_date','visit_time','table','status','updated_at'])
        request_common.log_change(request, item, ChangeLog.Action.UPDATED, 'Гость перенёс визит', {'Визит': {'было': old, 'стало': f'{search.day} {time}'}})
        if policy().notice_new:
            notice, created = BookingNotice.objects.get_or_create(request=item, kind='move')
            if not created:
                notice.read_by.clear()
                notice.created_at = timezone.now()
                notice.save(update_fields=['created_at'])
    return redirect('public_request_status', token=token)


@never_cache
@require_GET
def calendar(request, token):
    item = public_views.signed_request(token)
    interval = booking_interval(item)
    if not interval or item.status != 'confirmed':
        return HttpResponse('Календарь доступен для подтверждённого визита.', status=409)
    def stamp(value):
        return timezone.make_aware(value).astimezone(utc_timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    lines = ['BEGIN:VCALENDAR','VERSION:2.0','PRODID:-//Muller Hall//Booking//RU','BEGIN:VEVENT',f'UID:booking-{item.pk}-{item.created_at.timestamp()}@muller-hall', 'DTSTAMP:'+timezone.now().strftime('%Y%m%dT%H%M%SZ'),'DTSTART:'+stamp(interval[0]),'DTEND:'+stamp(interval[1]),'SUMMARY:Muller Hall','BEGIN:VALARM','TRIGGER:-PT2H','ACTION:DISPLAY','DESCRIPTION:Muller Hall','END:VALARM','END:VEVENT','END:VCALENDAR','']
    response = HttpResponse('\r\n'.join(lines), content_type='text/calendar; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="muller-hall.ics"'
    response['Referrer-Policy'] = 'no-referrer'
    return response

@never_cache
@require_GET
def move_options(request, token):
    if ratelimit.hit(f"public-move-options:{request_common.client_ip(request) or 'unknown'}", 60) > 60:
        return JsonResponse({"error": "Попробуйте через минуту."}, status=429)
    item = public_views.signed_request(token)
    if not can_move(item):
        return JsonResponse({"error": "Перенос недоступен."}, status=409)
    try:
        search = parse_search(item.service, request.GET.get("date"), item.guests, item.effective_duration)
        raw = request.GET.get("preferred", "")
        preferred = parse_time(raw) if raw else item.visit_time
        if raw and preferred is None:
            raise ValueError("Укажите корректное время.")
        return JsonResponse(availability_options(search, preferred=preferred, exclude_request_id=item.pk))
    except (ValueError, OverflowError) as exc:
        return JsonResponse({"error": str(exc)}, status=400)


def reminder_context(item):
    today = business_date()
    interval = booking_interval(item)
    future = bool(interval and interval[0] > timezone.localtime().replace(tzinfo=None))
    active = item.status not in ("completed", "cancelled") and not item.shift_state and future
    return {"guest_mail_enabled": mail_enabled(), "reminder_active": active,
            "reminder_configured": bool(item.reminder_email),
            "booking_min_date": today, "booking_max_date": today + timedelta(days=policy().horizon)}


@never_cache
@require_POST
def reminder_preferences(request, token):
    with operational_write():
        item = public_views.signed_request(token, lock=True)
        if request.POST.get("version") != request_common.version_of(item):
            return public_views.status_page(request, item, token, "Заявка изменилась. Обновите страницу.", 409)
        action = request.POST.get("action")
        if action == "remove":
            email = ""
        elif action == "save" and reminder_context(item)["reminder_active"]:
            if ratelimit.hit(f"guest-mail-change:{request_common.client_ip(request) or 'unknown'}", 600) > 5:
                return public_views.status_page(request, item, token, "Попробуйте позже.", 429)
            try:
                email = guest_email(request.POST.get("email"))
                if not email:
                    raise ValueError("Укажите email.")
            except ValueError as exc:
                return public_views.status_page(request, item, token, str(exc), 400)
        else:
            return public_views.status_page(request, item, token, "Действие недоступно.", 409)
        # Preference changes are versioned and never reset a sent reminder.
        item.reminder_email = email
        item.save(update_fields=["reminder_email", "updated_at"])
    return redirect("public_request_status", token=token)
