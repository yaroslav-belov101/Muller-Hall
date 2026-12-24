"""Descriptive weekday baseline; no personal data or inferred historical capacity."""
from datetime import timedelta
from statistics import mean
from django.db.models import Count, Sum, Q
from django.utils import timezone
from .analytics import Period, occupancy_report, filtered, percent, hours
from .booking import business_date
from .models import GuestRequest, ArchivedRequestTotal


def baseline(samples):
    if len(samples) < 4:
        return None
    return round(mean(samples), 1)


def build_forecast(horizon=14, service='', now=None):
    now = now or timezone.now()
    today = business_date(now)
    start = today - timedelta(days=56)
    end = today + timedelta(days=horizon)
    historical = filtered(GuestRequest.objects.filter(visit_date__gte=start, visit_date__lt=today, status='completed'), Period(start, today, service))
    counts = {r['visit_date']: r for r in historical.order_by().values('visit_date').annotate(visits=Count('pk'), guests=Sum('guests'))}
    # Monthly archive cannot be allocated to individual days reliably.
    archived = filtered(ArchivedRequestTotal.objects.filter(month__range=(start.replace(day=1), (today-timedelta(days=1)).replace(day=1))), Period(start,today,service)).exists()
    future = Period(today + timedelta(days=1), end, service)
    visits = filtered(GuestRequest.objects.filter(visit_date__range=(future.start, end)), future)
    booked = {r['visit_date']: r for r in visits.filter(is_walkin=False, status__in=('new','confirmed','in_progress')).order_by().values('visit_date').annotate(requests=Count('pk'), guests=Sum('guests'), confirmed=Count('pk', filter=Q(status='confirmed')))}
    occ = occupancy_report(future, visits.filter(status__in=("new", "confirmed", "in_progress")), now)
    rows = []
    for day in future.dates:
        samples = [start + timedelta(days=i) for i in range(56) if (start + timedelta(days=i)).weekday() == day.weekday()]
        # Zero days are included; historical closures cannot be reconstructed reliably.
        values = [counts.get(d, {}).get('guests', 0) for d in samples]
        expected = baseline(values) if counts and not archived else None
        b = booked.get(day, {})
        cap = occ['capacity_by_day'].get(day, 0)
        plan = occ['planned_by_day'].get(day, 0)
        rows.append(dict(date=day, expected=expected, low=min(values) if expected is not None else None, high=max(values) if expected is not None else None, booked=b.get('requests',0), confirmed=b.get('confirmed',0), guests=b.get('guests',0), capacity=hours(cap), planned=hours(plan), rate=percent(plan,cap)))
    return {'rows': rows, 'archive': archived, 'history_start': start, 'history_end': today-timedelta(days=1), 'has_history': bool(counts)}
