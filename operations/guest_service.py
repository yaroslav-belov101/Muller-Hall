"""Guest self-service; signed links, no external calendar dependencies."""
from datetime import timezone as utc_timezone
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import redirect
from django.utils import timezone
from django.utils.dateparse import parse_time
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST
from . import views
from .booking import booking_interval
from .models import BookingNotice, ChangeLog
from .public_booking import Availability, parse_search
from .venue import policy


def can_move(item):
    return views.can_guest_cancel(item) and item.service in ('table', 'bowling', 'billiards') and not item.extra_tables.exists()


@never_cache
@require_POST
def reschedule(request, token):
    with transaction.atomic():
        item = views.signed_request(token, lock=True)
        if not can_move(item) or request.POST.get('version') != views.version_of(item):
            return views.status_page(request, item, token, 'Перенос недоступен или заявка изменилась.', 409)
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
            return views.status_page(request, item, token, str(exc), 409)
        old = f'{item.visit_date} {item.visit_time}'
        item.visit_date, item.visit_time, item.table = search.day, time, table
        item.status = 'new'
        item.save(update_fields=['visit_date','visit_time','table','status','updated_at'])
        views.log_change(request, item, ChangeLog.Action.UPDATED, 'Гость перенёс визит', {'Визит': {'было': old, 'стало': f'{search.day} {time}'}})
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
    item = views.signed_request(token)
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
