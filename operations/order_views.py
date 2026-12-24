"""Private service ticket, preparation queue and management summary."""
from datetime import timedelta
from decimal import Decimal
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, F, Prefetch, Q, Sum, BigIntegerField, ExpressionWrapper
from django.db.models.functions import Cast, Round
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.dateparse import parse_date
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .booking import business_date
from .db_transactions import operational_write
from .menu_operations import current_actor
from .models import GuestRequest, MenuItem, ServiceOrder, ServiceOrderLine
from .request_common import safe_pk, staff_perm_required
from .roles import CHIEF, BARTENDER, staff_role
from . import service_orders as svc


def visits():
    return GuestRequest.objects.only("pk","visit_date","status","shift_state","table_id","guests")


def line_cents():
    # Convert each documented two-decimal unit price into integer kopecks before summing.
    return ExpressionWrapper(Cast(Round(F("unit_price") * 100), BigIntegerField()) * F("quantity"), output_field=BigIntegerField())


def tickets(lock=False):
    base = ServiceOrder.objects.select_for_update() if lock else ServiceOrder.objects.all()
    # Do not pull customer names, phone or notes into tickets, including waiter requests.
    return base.prefetch_related(Prefetch("visit", queryset=visits()))


def number(raw, minimum, maximum):
    if not raw or len(raw)>10 or not raw.isascii() or not raw.isdigit() or not minimum<=int(raw)<=maximum:
        raise svc.OrderError("Некорректное число.")
    return int(raw)


@never_cache
@staff_perm_required(svc.VIEW_PERMISSION)
@require_http_methods(["GET","POST"])
def visit_order(request,pk):
    if request.method=="POST":
        with operational_write():
            actor=current_actor(request)
            visit=get_object_or_404(visits().select_for_update(),pk=pk)
            if not svc.may_view(actor,visit):
                raise PermissionDenied
            try:
                order,created=svc.open_ticket(visit,actor)
            except svc.OrderError as exc:
                return render(request,"operations/order_open.html",{"visit":visit,"can_open":False,"error":str(exc)},status=409)
            return redirect("service_order_detail",pk=order.pk)
    visit=get_object_or_404(visits(),pk=pk)
    if not svc.may_view(request.user,visit):
        raise PermissionDenied
    existing=ServiceOrder.objects.filter(visit_id=visit.pk).first()
    if existing:
        return redirect("service_order_detail",pk=existing.pk)
    return render(request,"operations/order_open.html",{"visit":visit,"can_open":svc.visit_live(visit)})


def detail_page(request,order,error="",status=200):
    if not svc.may_view(request.user,order.visit):
        raise PermissionDenied
    lines=list(order.lines.all())
    query=request.GET.get("q","").strip()[:120]
    catalog=[]
    live=order.state=="open" and svc.visit_live(order.visit)
    if live:
        candidates=MenuItem.objects.filter(is_visible=True,section__is_visible=True,section__group__is_visible=True,
                price__isnull=False,is_stopped=False).exclude(stock_quantity=0).select_related("section__group").order_by("section__group__position","section__position","position","pk")
        needle=query.casefold().replace("ё","е")
        # Menu is a small curated catalog (v43 ships 94); preserve Cyrillic case-insensitive search.
        catalog=[item for item in candidates if not needle or needle in (item.name+" "+item.section.title).casefold().replace("ё","е")]
    return render(request,"operations/order_detail.html",{
        "order":order,"lines":lines,"catalog":catalog,"q":query,"live":live,
        "error":error,"bill":svc.bill_rows(lines,order.guest_count),
        "is_manager":svc.is_manager(request.user),"can_void_sent":svc.is_manager(request.user) or staff_role(request.user)==BARTENDER,"can_prepare":svc.can_prepare(request.user),
        "has_drafts":any(row.state=="draft" for row in lines),
        "can_close":order.state=="open" and all(row.state in ("served","void") for row in lines),
        "events":order.events.select_related("actor","line")[:30],
    },status=status)


@never_cache
@staff_perm_required(svc.VIEW_PERMISSION)
@require_http_methods(["GET","POST"])
def service_order_detail(request,pk):
    if request.method=="GET":
        return detail_page(request,get_object_or_404(tickets(),pk=pk))
    with operational_write():
        actor=current_actor(request)
        order=get_object_or_404(tickets(lock=True),pk=pk)
        if not svc.may_view(actor,order.visit):
            raise PermissionDenied
        if request.POST.get("revision")!=str(order.revision):
            return detail_page(request,order,"Заказ уже изменён. Проверьте актуальные данные.",409)
        action=request.POST.get("action")
        try:
            if action=="add":
                item=get_object_or_404(MenuItem.objects.select_for_update().select_related("section__group"),pk=safe_pk(request.POST.get("item")))
                svc.add_line(order,actor,item,number(request.POST.get("quantity"),1,99),
                             number(request.POST.get("guest_no"),0,order.guest_count))
            elif action=="send":
                svc.send_drafts(order,actor)
            elif action=="close":
                svc.close_ticket(order,actor,request.POST.get("confirm")=="1")
            elif action in ("prepare","ready","serve","void","guest","quantity"):
                line=get_object_or_404(order.lines.select_for_update(),pk=safe_pk(request.POST.get("line")))
                svc.change_line(order,actor,line,action,
                    guest_no=number(request.POST.get("guest_no"),0,order.guest_count) if action=="guest" else None,
                    quantity=number(request.POST.get("quantity"),1,99) if action=="quantity" else None,
                    confirm=request.POST.get("confirm")=="1")
            else:
                raise svc.OrderError("Неизвестная операция.")
        except svc.OrderError as exc:
            return detail_page(request,order,str(exc),400)
    messages.success(request,"Операция выполнена.")
    return redirect("service_order_detail",pk=pk)


@never_cache
@staff_perm_required(svc.PREP_PERMISSION)
@require_GET
def order_queue(request):
    if not svc.can_prepare(request.user):
        raise PermissionDenied
    rows=ServiceOrderLine.objects.filter(order__state="open",state__in=("queued","preparing","ready")).select_related("order").order_by("sent_at","pk")
    return render(request,"operations/order_queue.html",{"page":Paginator(rows,40).get_page(request.GET.get("page"))})


@never_cache
@staff_perm_required(svc.PREP_PERMISSION)
@require_POST
def order_prepare(request,pk):
    with operational_write():
        actor=current_actor(request)
        if not svc.can_prepare(actor):
            raise PermissionDenied
        row=get_object_or_404(ServiceOrderLine.objects.select_for_update(),pk=pk)
        order=get_object_or_404(ServiceOrder.objects.select_for_update(),pk=row.order_id)
        if request.POST.get("revision")!=str(order.revision):
            messages.error(request,"Заказ уже изменён. Очередь обновлена.")
            return redirect("order_queue")
        action=request.POST.get("action")
        if action not in ("prepare","ready"):
            raise PermissionDenied
        try:
            svc.change_line(order,actor,row,action)
        except svc.OrderError as exc:
            messages.error(request,str(exc))
            return redirect("order_queue")
    return redirect("order_queue")


@never_cache
@staff_perm_required(svc.VIEW_PERMISSION)
@require_GET
def order_history(request):
    if not svc.is_manager(request.user):
        raise PermissionDenied
    state=request.GET.get("state","")
    state=state if state in ServiceOrder.State.values else ""
    rows=ServiceOrder.objects.all()
    if state:
        rows=rows.filter(state=state)
    page=Paginator(rows,30).get_page(request.GET.get("page"))
    amounts=ServiceOrderLine.objects.filter(order_id__in=[o.pk for o in page],state__in=svc.ACTIVE_LINE_STATES).values("order_id").annotate(total=Sum(line_cents()))
    totals={row["order_id"]:Decimal(row["total"])/100 for row in amounts}
    for order in page:
        order.amount=totals.get(order.pk,Decimal("0"))
    return render(request,"operations/order_history.html",{"page":page,"state":state,"states":ServiceOrder.State.choices,
        "querystring":"state="+state if state else "","can_report":staff_role(request.user)==CHIEF and request.user.has_perm("operations.view_analytics")})


def report_period(values):
    today=business_date()
    try:
        raw_start, raw_end = values.get("start",""), values.get("end","")
        start=parse_date(raw_start) if raw_start else today-timedelta(days=6)
        end=parse_date(raw_end) if raw_end else today
        if start is None or end is None or start>end or (end-start).days>89 or end>today:
            raise ValueError
        return start,end,""
    except (ValueError,TypeError,OverflowError):
        return today-timedelta(days=6),today,"Выберите период до 90 дней, не позже текущей рабочей даты."


@never_cache
@staff_perm_required("operations.view_analytics")
@require_GET
def order_report(request):
    if staff_role(request.user)!=CHIEF:
        raise PermissionDenied
    start,end,error=report_period(request.GET)
    orders=ServiceOrder.objects.filter(business_day__range=(start,end))
    counts=orders.aggregate(closed=Count("pk",filter=Q(state="closed")),void=Count("pk",filter=Q(state="void")),
        open=Count("pk",filter=Q(state="open")))
    lines=ServiceOrderLine.objects.filter(order__in=orders.filter(state="closed"),state="served")
    totals=lines.aggregate(portions=Sum("quantity"),amount=Sum(line_cents()))
    top=list(lines.order_by().values("menu_item_ref","item_name").annotate(portions=Sum("quantity"),amount=Sum(line_cents())).order_by("-portions","menu_item_ref","item_name")[:50])
    for row in top:
        row["amount"]=Decimal(row["amount"])/100
    return render(request,"operations/order_report.html",{"start":start,"end":end,"error":error,"counts":counts,
        "totals":{"portions":totals["portions"] or 0,"amount":Decimal(totals["amount"] or 0)/100},"top":top})


@never_cache
@staff_perm_required(svc.MANAGE_PERMISSION)
@require_GET
def active_orders(request):
    if staff_role(request.user) != BARTENDER and not svc.is_manager(request.user):
        raise PermissionDenied
    candidates = visits().filter(visit_date=business_date(), status__in=svc.LIVE_STATUSES, shift_state__in=("seated", "bill"), table__isnull=False).order_by("table_id", "pk")
    page = Paginator(candidates, 30).get_page(request.GET.get("page"))
    rows = [(visit, visit.table.label) for visit in page if svc.visit_live(visit)]
    return render(request, "operations/order_active.html", {"rows": rows, "page": page})
