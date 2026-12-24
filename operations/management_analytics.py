"""Operational comparison, resource and aggregate staffing analysis.

Reads only grouped/non-contact fields. Archived guest records have no daily
granularity, so comparisons are explicitly limited to retained bookings.
"""
from collections import Counter, defaultdict
from datetime import timedelta, timezone as utc
from django.db.models import Count, Q, Sum
from django.utils import timezone

from .analytics import Period, SERVICES, DAY, filtered, hours, merge, occupancy_report, parse_period, percent, report_visits
from .booking import business_date
from .models import ArchivedRequestTotal, GuestRequest, PlannedShift, StaffShift

METRICS = ("bookings", "completed", "guests", "walkins", "cancelled", "no_show",
           "guest_cancel", "staff_cancel", "unknown_cancel")
GROUPS = {"day": "Дни", "week": "Недели", "month": "Месяцы"}
COMPARE_METRICS = (("bookings", "Бронирования"), ("completed", "Завершённые визиты"),
                   ("guests", "Гостей по завершённым визитам"), ("cancelled", "Отменённые брони"),
                   ("no_show", "Отмеченные неявки"), ("walkins", "Завершённые без брони"))


def parse_management(params, now=None):
    period = parse_period(params, now)
    group = params.get("group", "") or ("day" if period.days <= 31 else "week" if period.days <= 90 else "month")
    if group not in GROUPS:
        raise ValueError("Выберите группировку: дни, недели или месяцы.")
    return period, group


def accumulate(target, status, walkin, reason, n, guests):
    if not walkin:
        target["bookings"] += n
        if status == "cancelled":
            target["cancelled"] += n
            key = {"no_show": "no_show", "guest": "guest_cancel", "staff": "staff_cancel"}.get(reason, "unknown_cancel")
            target[key] += n
    if status == "completed":
        target["completed"] += n
        target["guests"] += guests or 0
        if walkin:
            target["walkins"] += n


def values(counter):
    return {**{k: counter[k] for k in METRICS},
            "cancel_rate": percent(counter["cancelled"], counter["bookings"]),
            "no_show_rate": percent(counter["no_show"], counter["bookings"])}


def bucket_key(day, group):
    if group == "week":
        return day-timedelta(days=day.weekday())
    if group == "month":
        return day.replace(day=1)
    return day


def comparison_rows(current, previous):
    rows = []
    for key, label in COMPARE_METRICS:
        a, b = current[key], previous[key]
        rows.append({"key": key, "label": label, "current": a, "previous": b, "delta": a-b,
                     "relative": round(100*(a-b)/b, 1) if b else None, "unit": "count"})
    for key, label in (("cancel_rate", "Доля отмен, %"), ("no_show_rate", "Доля отмеченных неявок, %")):
        a, b = current[key], previous[key]
        rows.append({"key": key, "label": label, "current": a, "previous": b,
                     "delta": round(a-b,1) if a is not None and b is not None else None, "relative": None, "unit": "pp"})
    return rows


def booking_comparison(period, group):
    """One grouped query covers both equal, adjacent windows."""
    previous = Period(period.start-period.days*DAY, period.start-DAY, period.service)
    rows = filtered(GuestRequest.objects.filter(visit_date__range=(previous.start, period.end)), period).order_by().values(
        "visit_date","service","status","is_walkin","cancellation_reason").annotate(n=Count("pk"), guest_total=Sum("guests"))
    daily = defaultdict(Counter)
    service_current, service_previous = defaultdict(Counter), defaultdict(Counter)
    totals_current, totals_previous = Counter(), Counter()
    for row in rows.iterator(chunk_size=500):
        day = row["visit_date"]
        args = (row["status"],row["is_walkin"],row["cancellation_reason"],row["n"],row["guest_total"])
        if day >= period.start:
            for dest in (totals_current, daily[day], service_current[row["service"]]):
                accumulate(dest,*args)
        else:
            for dest in (totals_previous, service_previous[row["service"]]):
                accumulate(dest,*args)
    groups = {}
    for day in period.dates:
        key = bucket_key(day,group)
        bucket = groups.setdefault(key, {"start":day,"end":day,"metrics":Counter()})
        bucket["end"] = day
        bucket["metrics"].update(daily[day])
    trend = []
    for bucket in groups.values():
        start,end = bucket["start"],bucket["end"]
        label = start.strftime("%d.%m") if start==end else (start.strftime("%m.%Y") if group=="month" else f"{start:%d.%m}–{end:%d.%m}")
        trend.append({"start":start,"end":end,"label":label,**values(bucket["metrics"])})
    current, old = values(totals_current), values(totals_previous)
    service_rows = [{"name": label,"current":values(service_current[key]),"previous":values(service_previous[key])}
                    for key,label in SERVICES.items() if not period.service or period.service == key]
    return {"period":period,"previous":previous,"current":current,"previous_values":old,
            "comparison":comparison_rows(current,old),"trend":trend,"services":service_rows,"group":group,"group_label":GROUPS[group]}


def staffing_hours(period, now):
    """Two projected interval queries; merge per employee, clip, split by local hour.

    Staffing is venue-wide, independent of service filter. Open hours are only
    the additional seconds not covered by a closed interval for that employee.
    """
    lower, upper = period.bounds
    actual_upper = min(upper, now.astimezone(utc.utc))
    closed, opened, planned = defaultdict(list), defaultdict(list), defaultdict(list)

    def add(target, employee, left, right, cap):
        left = max(left.astimezone(utc.utc), lower)
        right = min(right.astimezone(utc.utc), cap)
        if left < right:
            target[employee].append((left,right))

    actual = StaffShift.objects.filter(started_at__lt=actual_upper).filter(
        Q(ended_at__gt=lower) | Q(ended_at__isnull=True)).order_by().values_list("employee_id","started_at","ended_at")
    for employee,start,end in actual.iterator(chunk_size=500):
        add(closed if end else opened, employee,start,end or now,actual_upper)
    plans = PlannedShift.objects.filter(cancelled_at__isnull=True, starts_at__lt=upper,
        ends_at__gt=lower).order_by().values_list("employee_id","starts_at","ends_at")
    for employee,start,end in plans.iterator(chunk_size=500):
        add(planned,employee,start,end,upper)

    counters = {key: Counter() for key in ("planned","closed","actual")}
    per_day = {key: Counter() for key in counters}

    def split(intervals, key):
        for start,end in merge(intervals):
            cursor = start
            while cursor < end:
                local = timezone.localtime(cursor)
                slot = local.hour if local.hour >= 4 else local.hour+24
                # Step to the next local-hour boundary in elapsed time.
                next_hour = cursor + timedelta(minutes=60-local.minute, seconds=-local.second, microseconds=-local.microsecond)
                right = min(end,next_hour)
                seconds = (right-cursor).total_seconds()
                counters[key][slot] += seconds
                per_day[key][business_date(cursor)] += seconds
                cursor = right
    for employee in closed.keys() | opened.keys() | planned.keys():
        split(planned[employee],"planned")
        split(closed[employee],"closed")
        split(closed[employee]+opened[employee],"actual")
    def row(source,key):
        p,c,a = (source[name][key] for name in ("planned","closed","actual"))
        return {"planned":round(p/3600,2),"closed":round(c/3600,2),"open":round(max(0,a-c)/3600,2)}
    hourly = [{"label":f"{h%24:02d}:00"+(" +1" if h>=24 else ""),**row(counters,h)} for h in range(4,28)]
    daily = [{"date": d, **row(per_day,d)} for d in period.dates]
    p,c,a = (sum(counters[key].values()) for key in ("planned","closed","actual"))
    return {"hourly":hourly,"daily":daily,"planned":round(p/3600,2),"closed":round(c/3600,2),
            "open":round(max(0,a-c)/3600,2),"open_employees":sum(bool(v) for v in opened.values())}


def build_management_report(period, group, now=None):
    now = now or timezone.now()
    report = booking_comparison(period,group)
    occupancy = occupancy_report(period, report_visits(period), now)
    staff = staffing_hours(period,now)
    previous = report["previous"]
    archive = filtered(ArchivedRequestTotal.objects.filter(month__range=(previous.start.replace(day=1),period.end.replace(day=1))),period).exists()
    for row in report["trend"]:
        begin,end = row["start"],row["end"]
        days = [begin+i*DAY for i in range((end-begin).days+1)]
        plan = sum(occupancy["planned_by_day"].get(d,0) for d in days)
        capacity = sum(occupancy["capacity_by_day"].get(d,0) for d in days)
        actual = sum(occupancy["actual_by_day"].get(d,0) for d in days)
        tracking = occupancy["tracking_day"]
        row.update(planned=hours(plan),capacity=hours(capacity),rate=percent(plan,capacity),
                   actual=hours(actual) if occupancy["actual_hours"] is not None and tracking and end>=tracking else None)
    maximum = max([max(row["bookings"],row["completed"]) for row in report["trend"]]+[1])
    chart = [{"label":row["label"], **{k:row[k] for k in ("bookings","completed","cancelled","no_show","guests")},
              "bookings_bar":round(row["bookings"]*100/maximum),"completed_bar":round(row["completed"]*100/maximum)}
              for row in report["trend"]]
    report.update({"occupancy":occupancy,"staffing":staff,"archive_overlap":archive,"current_partial":period.end == business_date(now),
                   "chart":chart,"tables":sorted(occupancy["tables"],key=lambda r:(r["rate"] is None,-(r["rate"] or 0),r["name"].casefold()))})
    return report
