"""Role-scoped snapshot of the current service. No contact or payment identifiers."""
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import F
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from .booking import business_date
from .models import (BookingNotice, GuestCall, GuestRequest, MemberVisit, MenuItem,
                     StaffNotice)
from .roles import staff_role, WAITER, BARTENDER, ADMIN, CHIEF
from .shifts import assigned_resource_ids
from .menu_operations import PUBLISHED


def assigned_table_ids(visit):
    return {t.pk for t in visit.extra_tables.all()} | ({visit.table_id} if visit.table_id else set())


@login_required
@never_cache
@require_GET
def live(request):
    user = request.user
    role = staff_role(user)
    if not role:
        raise PermissionDenied
    manager = role in (ADMIN, CHIEF)
    mine = assigned_resource_ids(user) if role == WAITER else set()
    now, day = timezone.now(), business_date()
    events, tables, queue = [], {}, []
    counts = dict(tables=0, waiting=0, ready=0, delayed=0, calls=0)

    def add(kind, key, label, url, priority=2, repeat=False):
        events.append(dict(id=f"{kind}-{key}", kind=kind, label=label, url=url,
                           priority=priority, repeat=repeat))

    visits = GuestRequest.objects.filter(visit_date=day, status__in=["confirmed","in_progress"],
        shift_state__in=["seated","bill"], table__isnull=False).select_related(
        "service_order", "table").prefetch_related("extra_tables","service_order__lines")
    visible = set()
    for visit in visits:
        ids = assigned_table_ids(visit)
        if role == WAITER and (not ids or not ids.issubset(mine)):
            continue
        if not visit.table.is_active or any(not t.is_active for t in visit.extra_tables.all()):
            continue
        visible.add(visit.pk)
        counts["tables"] += len(ids)
        ticket = getattr(visit, "service_order", None)
        ready, amount = 0, 0
        if ticket and ticket.state=="open":
            for line in ticket.lines.all():
                if line.state in ("draft","void"):
                    continue
                amount += line.subtotal
                if role != WAITER and line.state != "served":
                    queue.append([line.pk, ticket.revision, line.state])
                label = f"{visit.table.label} · {line.item_name} × {line.quantity}"
                if line.state=="ready":
                    ready += 1
                    counts["ready"] += 1
                    if role != BARTENDER:
                        add("ready",line.pk,"Готово · "+label,f"/staff/orders/{ticket.pk}/",1)
                if line.state in ("queued","preparing"):
                    counts["waiting"] += 1
                    minutes = int((now-line.sent_at).total_seconds()//60)
                    if role != WAITER:
                        add("kitchen",line.pk, f"{label} · {minutes} мин", "/staff/orders/queue/#line-"+str(line.pk),1 if minutes>=15 else 3)
        if role != BARTENDER:
            for pk in ids:
                tables[pk] = dict(total=str(amount) if amount else "", ready=ready, calls=[])
    if role != BARTENDER:
        calls = GuestCall.objects.filter(handled=None).exclude(visit__status__in=["completed","cancelled"])
        if not manager:
            calls = calls.filter(visit_id__in=visible)
        for c in calls.select_related("visit__table").prefetch_related("visit__extra_tables").order_by("created"):
            counts["calls"] += 1
            minutes = max(0,int((now-c.created).total_seconds()//60))
            late = minutes>=3 and (c.kind!="food" or c.visit_id in visible)
            counts["delayed"] += int(late)
            label = c.visit.table.label if c.visit.table else f"Заявка №{c.visit_id}"
            add("service",c.pk, ("Срочно · " if late else "")+f"{label} · {c.get_kind_display()} · {minutes} мин",
                f"/staff/guests/#call-{c.pk}",0 if late else 1,late)
            if c.visit_id in visible:
                for pk in assigned_table_ids(c.visit):
                    if pk in tables:
                        tables[pk]["calls"].append(c.get_kind_display())
    if manager:
        for n in BookingNotice.objects.exclude(read_by=user)[:20]:
            add("booking",n.pk,f"{n.get_kind_display()} №{n.request_id}",f"/staff/requests/{n.request_id}/")
        for r in MemberVisit.objects.filter(score__lte=2).order_by("-pk")[:10]:
            add("review",r.pk,f"Оценка {r.score}/5 · визит №{r.visit_id}","/staff/guests/#quality")
    if role != WAITER:
        for item in MenuItem.objects.filter(PUBLISHED,stock_quantity__lte=F("stock_threshold")).order_by("stock_quantity")[:20]:
            add("stock",item.pk,f"{item.name} · осталось {item.stock_quantity}",f"/staff/menu/stock/{item.pk}/",3)
    if role == CHIEF:
        from .mail_delivery import problem_counts
        from django.core.cache import cache
        if cache.get("service:server-error"):
            add("system","error","Ошибка сервера за последние 15 минут","/staff/system/",0)
        problems = problem_counts()
        if problems["failed"] or problems["uncertain"]:
            add("system","mail","Проверьте доставку уведомлений","/staff/system/",1)
    for n in StaffNotice.objects.filter(recipient=user,read_at=None)[:10]:
        add("shift",n.pk,n.message,"/staff/my-notices/")
    events.sort(key=lambda e:e["priority"])
    return JsonResponse(dict(events=events,tables=tables,counts=counts,queue=queue,owner=user.pk,role=role))


@login_required
@never_cache
@require_GET
def service_report(request):
    from datetime import timedelta
    from decimal import Decimal
    from django.db.models import Avg, Count, Sum
    from django.shortcuts import render
    from .models import ClubReceipt

    if staff_role(request.user) != CHIEF:
        raise PermissionDenied
    days = int(request.GET["days"]) if request.GET.get("days") in ("7","30","90") else 30
    end = timezone.localdate()
    start = end - timedelta(days=days-1)
    period = (start,end)
    receipts = ClubReceipt.objects.filter(created__date__range=period)
    totals = receipts.aggregate(r=Sum("paid",default=0),k=Sum("kopecks",default=0),n=Count("pk"))
    total = totals["r"]+Decimal(totals["k"])/100
    guests = receipts.values("member_id").annotate(n=Count("pk"))
    guests_n, repeat_n = guests.count(), guests.filter(n__gt=1).count()
    cancelled = GuestRequest.objects.regular().filter(visit_date__range=period,status="cancelled")
    calls = GuestCall.objects.filter(created__date__range=period, handled__isnull=False)
    team = calls.values("actor__username").annotate(n=Count("pk"),delay=Avg(F("handled")-F("created"))).order_by("-n")
    people = [(r["actor__username"] or "Без сотрудника",r["n"],round(r["delay"].total_seconds())) for r in team]
    return render(request,"operations/service_report.html",dict(
        start=start,end=end,amount=total,receipts=totals["n"],average=total/totals["n"] if totals["n"] else None,
        repeat=repeat_n,guests=guests_n,people=people,cancelled=cancelled.count(),
        absent=cancelled.filter(cancellation_reason="no_show").count()))
