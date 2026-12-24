"""Guest pages and staff-managed services."""
from datetime import datetime, timedelta, time
from urllib.parse import urlencode
from uuid import uuid4, UUID

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q, Sum, Count, Avg
from django.db import connection
import re
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import member, venue
from .db_transactions import operational_write
from .member_auth import current, digest
from .member_places import choices
from .models import (DishRating, GuestPortal, GuestPreferences, GuestThread, GuestMessage, HallEvent, EventSeat,
                     Companion, Evening, HallTable, MenuSection, DURATION_CHOICES, ServiceOrderLine)
from .public_booking import parse_search, Availability, starts
from .roles import staff_role, CHIEF, ADMIN

GROUPS = {
    "Основное": {"home":"Главная", "bookings":"Бронирования", "orders":"Мои заказы", "hall":"Схема зала"},
    "В заведении": {"menu":"Меню", "cart":"Корзина", "favorites":"Избранное", "entertainment":"Развлечения",
                    "events":"Афиша", "friends":"Компания и планы"},
    "Привилегии": {"club":"Müller Club", "offers":"Акции", "certificates":"Сертификаты"},
    "Личное": {"notifications":"Уведомления", "reviews":"Отзывы", "support":"Поддержка",
               "profile":"Мой профиль", "settings":"Настройки"},
}
TITLES = {key:title for group in GROUPS.values() for key,title in group.items()}
TITLES["more"] = "Все разделы"
OPTIONAL = ("entertainment","events","friends","certificates","support","hall","offers")
SERVICES = dict(HallTable.OnlineService.choices)
number = member.number


def url(key):
    return "/my/" if key=="home" else f"/my/{key}/"


def text(post, key, size=1000, required=True):
    value = post.get(key,"").strip()
    if (required and not value) or len(value)>size:
        raise ValueError("Проверьте поле сообщения или название.")
    return value


def config():
    return GuestPortal.objects.filter(pk=1).first() or GuestPortal()


def nav(disabled):
    return [(title, [(k,v,url(k)) for k,v in group.items() if k not in disabled]) for title,group in GROUPS.items()]


def notify(ctx):
    m = ctx["m"]
    notices = []
    def add(kind, label, page, stamp):
        notices.append((digest(str((kind,label,stamp))),kind,label,url(page)))
    for thread in m.guestthread_set.order_by("-updated")[:40]:
        add("Обращения", thread.topic+" · "+thread.state, "certificates" if thread.amount else "support", (thread.pk,thread.updated))
    for link in ctx["active"]+ctx["past"][:15]:
        v = link.visit
        add("Визиты",f"№{v.pk} · {v.get_service_display()} · {v.get_status_display()}","bookings",v.pk)
        for c in v.calls.all():
            status = "отклонено" if c.declined else "выполнено" if c.handled else "в работе" if c.taken else "отправлено"
            add("Заказы",f"№{v.pk} · {c.get_kind_display()} · {status}","orders",c.pk)
        if link.live:
            for line in getattr(link,"lines",[]):
                add("Заказы",line.item_name+" · "+line.get_state_display(),"orders",line.pk)
    for gift in ctx["gifts"]:
        add("Подарки",f"{gift.title} · до {gift.expires:%d.%m.%Y}","club",gift.pk)
    for seat in m.eventseat_set.select_related("event").filter(event__starts__gte=timezone.now()):
        add("Афиша",seat.event.title+(" · места подтверждены" if seat.event.published else " · отменено"),"events",seat.pk)
    ctx["notices"] = notices[:300]
    ctx["unread"] = sum(n[0] not in ctx["prefs"].read for n in ctx["notices"])


def move(request, m, key, prefs):
    p = request.POST
    action = p.get("action")
    if action=="revoke" and key=="settings":
        device=number(p.get("device"))
        if device==request.session.get("guest_device"):
            raise ValueError("Для этого устройства используйте кнопку выхода.")
        m.devices.filter(pk=device).update(revoked=True)
    elif action=="rate_dish" and key=="menu":
        dish=get_object_or_404(member.MENU,pk=number(p.get("dish")))
        if not served(m).filter(menu_item=dish).exists():
            raise PermissionDenied
        DishRating.objects.update_or_create(member=m,dish=dish,defaults=dict(
            score=number(p.get("score"),1,5),comment=text(p,"comment",400,False)))
        messages.success(request,"Оценка сохранена.")
        return redirect(f"/my/menu/{dish.pk}/")
    elif action=="merge" and key=="friends":
        plan=get_object_or_404(Evening,pk=number(p.get("plan")),owner=m)
        added=0
        for guest in plan.companion_set.filter(accepted=True):
            for item_id, entry in guest.basket.items():
                if item_id in m.basket or len(m.basket)>=40:
                    continue
                item=member.MENU.filter(pk=item_id).first()
                if not item or item.effective_stopped or not item.price or (item.stock_quantity is not None and item.stock_quantity<entry["qty"]):
                    continue
                m.basket[item_id]=dict(name=item.name,price=str(item.price),qty=entry["qty"],modifier=entry.get("modifier",""))
                added+=1
        m.save(update_fields=["basket"])
        messages.info(request,f"Добавлено позиций по текущим ценам · {added}. Дубли и недоступные блюда пропущены. Проверьте количество.")
        return redirect(url("cart"))
    elif action=="preferences" and key=="settings":
        prefs.theme = p.get("theme") if p.get("theme") in ("dark","light","auto") else "auto"
        prefs.large, prefs.reduced = "large" in p, "reduced" in p
        prefs.avoid = text(p,"avoid",180,False)
        prefs.save(update_fields=["theme","large","reduced","avoid"])
    elif action=="read" and key=="notifications":
        prefs.read = p.getlist("notice")[:300]
        prefs.save(update_fields=["read"])
    elif action=="seat" and key=="events":
        event = get_object_or_404(HallEvent, pk=number(p.get("event")), published=True, starts__gt=timezone.now())
        seats = event.eventseat_set
        count = number(p.get("count"),0,30)
        if not count:
            seats.filter(member=m).delete()
        elif (seats.exclude(member=m).aggregate(n=Sum("count"))["n"] or 0)+count > event.capacity:
            raise ValueError("Мест уже недостаточно. Выберите меньше участников.")
        else:
            seats.update_or_create(member=m,defaults={"count":count})
    elif action in ("thread","reply") and key in ("support","certificates"):
        if action=="thread":
            amount = number(p.get("amount"),100,100000) if key=="certificates" else 0
            topic = "Сертификат" if amount else text(p,"topic",90)
            item = GuestThread.objects.create(member=m,amount=amount,topic=topic)
        else:
            item = get_object_or_404(GuestThread, member=m,pk=number(p.get("thread")))
            if not item.amount:
                item.state = "Новая"
            item.save()
        GuestMessage.objects.create(thread=item,text=text(p,"body"))
    elif action=="favorite_place" and key=="hall":
        m.favorite_place = get_object_or_404(HallTable.objects.exclude(online_service=""),pk=number(p.get("place")),is_active=True)
        m.save(update_fields=["favorite_place"])
    elif action in ("plan","rsvp","rotate","remove_plan") and key=="friends":
        if action=="plan":
            count = number(p.get("people"),1,30)
            intervals,plan = [],[]
            for i in range(4):
                service = p.get(f"service{i}")
                if not service:
                    continue
                search = parse_search(service,p.get("date"),count,p.get(f"duration{i}"))
                clock = time.fromisoformat(p.get(f"time{i}","") or "00:00") if p.get(f"time{i}") else None
                start = next((t for t in starts(search,timezone.localtime()) if t.time()==clock),None)
                if not start:
                    raise ValueError("Проверьте время, график заведения и шаг в 30 минут.")
                end = start+timedelta(minutes=search.duration)
                if any(start<b and end>a for a,b in intervals):
                    raise ValueError("Услуги пересекаются по времени.")
                intervals.append((start,end))
                plan.append(dict(start=start.isoformat(),label=f"{start:%d.%m %H:%M}–{end:%H:%M} · {SERVICES[service]}",
                    query=urlencode(dict(repeat=service,date=search.day,people=count,duration=search.duration,time=clock.strftime("%H:%M")))))
            if not plan:
                raise ValueError("Добавьте хотя бы одну услугу.")
            Evening.objects.create(owner=m,title=text(p,"title",80),people=count,plan=sorted(plan,key=lambda r:r["start"]))
        else:
            try:
                token = UUID(p.get("token",""))
            except ValueError:
                raise ValueError("Неверное приглашение.") from None
            event = get_object_or_404(Evening,token=token)
            if action=="rsvp":
                accepted = p.get("answer")=="yes"
                if accepted and event.companion_set.filter(accepted=True).exclude(member=m).count()>=event.people-1:
                    raise ValueError("Компания уже в сборе.")
                Companion.objects.update_or_create(evening=event,member=m,defaults=dict(name=text(p,"name",60),
                    accepted=accepted,wishes=text(p,"wishes",300,False),basket=m.basket if accepted and "share" in p else {}))
            elif event.owner_id!=m.pk:
                raise PermissionDenied
            elif action=="rotate":
                event.token=uuid4()
                event.save()
            else:
                event.delete()
    else:
        raise Http404
    messages.success(request,"Изменения сохранены.")
    return redirect(url(key))


def served(m):
    return ServiceOrderLine.objects.filter(order__visit__membership__member=m,state="served")


def matches(field, value):
    if connection.vendor=="sqlite":
        return Q(**{field+"__iregex":re.escape(value)})
    return Q(**{field+"__icontains":value})


def show(request,ctx,key="home",pk=None):
    if key not in TITLES:
        raise Http404
    m, site = ctx["m"], config()
    if key in site.disabled and key not in ("certificates","support","events","friends"):
        raise Http404
    prefs,_ = GuestPreferences.objects.get_or_create(member=m)
    if request.method=="POST" and request.POST.get("portal"):
        try:
            with operational_write():
                m=current(request)
                if not m:
                    raise PermissionDenied
                if key in config().disabled and not (key=="events" and request.POST.get("count")=="0") and not (key=="friends" and request.POST.get("action") in ("rotate","remove_plan")):
                    raise ValueError("Раздел временно закрыт.")
                return move(request,m,key,prefs)
        except ValueError as exc:
            messages.error(request,str(exc))
            return redirect(url(key))
    q = request.GET
    live = next((l for l in ctx["active"] if l.live),None)
    hidden = set(site.disabled)
    if "certificates" in hidden and m.guestthread_set.filter(amount__gt=0).exists():
        hidden.remove("certificates")
    if "support" in hidden and m.guestthread_set.filter(amount=0).exists():
        hidden.remove("support")
    if "events" in hidden and m.eventseat_set.exists():
        hidden.remove("events")
    if "friends" in hidden and (m.evening_set.exists() or m.companion_set.exists()):
        hidden.remove("friends")
    ctx.update(key=key,title=TITLES[key],groups=nav(hidden),site=site,prefs=prefs,live_visit=live,
        services=SERVICES,durations=DURATION_CHOICES,today=timezone.localdate(),hours=venue.hours(timezone.localdate()))
    ctx["tabs"] = [("home","Мой стол" if live else "Главная"),("menu","Меню"),("orders" if live else "bookings","Заказ" if live else "Визиты"),
                   ("club","Клуб"),("more","Ещё")]
    ctx["tabs"] = [(k,t,url(k)) for k,t in ctx["tabs"]]
    all_links=ctx["active"]+ctx["past"]
    if key in ("bookings","orders") and pk:
        ctx["detail"]=next((l for l in all_links if l.visit_id==pk),None)
        if not ctx["detail"]:
            raise Http404
    if key=="settings":
        ctx.update(devices=m.devices.order_by("-created")[:20],now=timezone.now())
    if key=="profile":
        ctx.update(portions=served(m).aggregate(n=Sum("quantity"))["n"] or 0,
                   reviews_count=m.visits.exclude(score=None).count(),
                   best=served(m).values("item_name").annotate(n=Sum("quantity")).order_by("-n").first())
    if key=="bookings" and q.get("status"):
        ctx["filtered"]=[l for l in all_links if l.visit.status==q["status"]]
    if key=="orders":
        ctx["tickets"]=[l for l in all_links if (getattr(l,"lines",None) or any(c.kind=="food" for c in l.visit.calls.all()))
                        and (not q.get("date") or str(l.visit.visit_date)==q["date"])]
    if key in ("home","events"):
        events = HallEvent.objects.filter(starts__gt=timezone.now(),published=True).annotate(booked=Sum("eventseat__count")).order_by("starts")
        seats = dict(m.eventseat_set.values_list("event_id","count"))
        if "events" in site.disabled:
            events=events.filter(pk__in=seats.keys())
        ctx["events"] = list(events[:3] if key=="home" else events)
        for event in ctx["events"]:
            event.left=event.capacity-(event.booked or 0)
            event.mine=seats.get(event.pk,0)
    if key in ("home","menu","favorites","profile"):
        popular=ServiceOrderLine.objects.filter(state="served").values("menu_item_id").annotate(n=Sum("quantity")).order_by("-n")
        ctx["favs"]=list(m.favorites.values_list("pk",flat=True))
        items=member.MENU
        if key=="menu" and pk:
            dish=get_object_or_404(items,pk=pk)
            ctx.update(dish=dish,can_rate=served(m).filter(menu_item=dish).exists(),
                       rating=dish.guest_ratings.filter(member=m).first(),
                       average=dish.guest_ratings.aggregate(n=Avg("score"))["n"],related=items.filter(section=dish.section).exclude(pk=pk)[:3])
            prefs.recent=([pk]+[i for i in prefs.recent if i!=pk])[:12]
            prefs.save(update_fields=["recent"])
        elif key=="menu":
            term=q.get("q","").strip()[:100]
            if term:
                items=items.filter(matches("name",term)|matches("description",term))
            if q.get("section","").isascii() and q.get("section","").isdigit() and len(q["section"])<10:
                items=items.filter(section_id=q["section"])
            if q.get("vegan"):
                items=items.filter(vegan=True)
            if q.get("max","").isascii() and q.get("max","").isdigit() and len(q["max"])<=7:
                items=items.filter(price__lte=q["max"])
            for part in q.get("avoid",prefs.avoid)[:180].split(",")[:8]:
                if part.strip():
                    items=items.exclude(matches("allergens",part.strip())|matches("description",part.strip()))
            order={"low":"price","high":"-price","name":"name"}.get(q.get("sort"),"position")
            params=q.copy()
            params.pop("page",None)
            ctx.update(catalog=Paginator(items.order_by(order,"pk"),18).get_page(q.get("page")),
                       query=params.urlencode(),sections=MenuSection.objects.filter(is_visible=True,group__is_visible=True),
                       avoid=q.get("avoid",prefs.avoid))
        else:
            ctx.update(recent=items.filter(pk__in=prefs.recent)[:6], popular=items.filter(pk__in=popular.values("menu_item_id")[:6]),
                       completed=sum(l.visit.status=="completed" for l in ctx["past"]))
    if key=="hall":
        try:
            service=q.get("service","table")
            search=parse_search(service,q.get("date",str(ctx["today"])),q.get("people","2"),q.get("duration","120"))
            slots=Availability(search).slots()
            clock=q.get("time") or next((s["time"] for s in slots if s["status"]=="available"),"")
            ctx.update(search=search,slots=slots,clock=clock)
            if clock and clock in [s["time"] for s in slots]:
                tables=[]
                for table,free in choices(search,time.fromisoformat(clock)):
                    query=urlencode(dict(repeat=service,date=search.day,people=search.guests,duration=search.duration,time=clock,place=table.label))
                    tables.append((table,free,query))
                ctx["tables"]=tables
        except ValueError as exc:
            ctx["problem"]=str(exc)
    if key=="friends":
        if q.get("join"):
            try:
                token=UUID(q["join"])
            except ValueError:
                raise Http404
            ctx["invitation"]=get_object_or_404(Evening,token=token)
        ctx["plans"]=m.evening_set.prefetch_related("companion_set").order_by("-pk")
        for plan in ctx["plans"]:
            plan.invite=request.build_absolute_uri("/my/friends/?join="+str(plan.token))
        ctx["joined"]=m.companion_set.select_related("evening")
    if key in ("support","certificates"):
        ctx["threads"]=m.guestthread_set.filter(amount__gt=0) if key=="certificates" else m.guestthread_set.filter(amount=0)
        ctx["threads"]=ctx["threads"].prefetch_related("entries").order_by("-updated")
    if key=="reviews":
        ctx["reviews"]=[l for l in ctx["past"] if l.visit.status=="completed"]
    notify(ctx)
    return render(request,"member/home.html",ctx)


def staff_change(request, chief):
    p=request.POST
    action=p.get("action")
    if action in ("configure","publish","cancel"):
        if not chief:
            raise PermissionDenied
        if action=="configure":
            values={k:text(p,k,100 if k in ("headline","contact") else 1200,False)
                    for k in ("headline","contact","kids","bowling","billiards")}
            values["disabled"]=[k for k in OPTIONAL if k in p.getlist("disabled")]
            GuestPortal.objects.update_or_create(pk=1,defaults=values)
        elif action=="cancel":
            HallEvent.objects.filter(pk=number(p.get("event"))).update(published=False)
        else:
            try:
                start=timezone.make_aware(datetime.strptime(p.get("starts",""),"%Y-%m-%dT%H:%M"))
            except ValueError:
                raise ValueError("Укажите дату начала.") from None
            if start<=timezone.now():
                raise ValueError("Укажите будущее время.")
            HallEvent.objects.create(title=text(p,"title",100),description=text(p,"body"),starts=start,
                                     capacity=number(p.get("capacity"),1,5000))
        return
    t=get_object_or_404(GuestThread.objects.select_for_update(),pk=number(p.get("thread")))
    if action=="answer":
        note=text(p,"body")
        if not t.amount:
            t.state="Закрыта" if "close" in p else "Есть ответ"
    elif action=="activate" and t.amount and t.state=="Новая" and p.get("confirmed"):
        t.state="Активен"
        t.balance=t.amount
        note="Оплата подтверждена. Сертификат активирован."
    elif action=="debit" and t.amount and t.state=="Активен" and p.get("confirmed"):
        if p.get("version")!=str(t.balance):
            raise ValueError("Баланс изменился. Обновите страницу.")
        if str(t.code)!=p.get("code","").strip().lower():
            raise ValueError("Проверьте код сертификата.")
        amount=number(p.get("amount"),1,t.balance)
        t.balance-=amount
        if not t.balance:
            t.state="Использован"
        note=f"Использовано {amount} ₽. Осталось {t.balance} ₽."
    else:
        raise ValueError("Действие недоступно. Проверьте статус и подтверждение.")
    t.save()
    t.entries.create(text=note,staff=True,actor=request.user)


@never_cache
@login_required
@require_http_methods(["GET","POST"])
def manage(request):
    role=staff_role(request.user)
    if role not in (ADMIN,CHIEF):
        raise PermissionDenied
    if request.method=="POST":
        try:
            with operational_write():
                staff_change(request,role==CHIEF)
            messages.success(request,"Изменения сохранены.")
        except ValueError as exc:
            messages.error(request,str(exc))
        return redirect("portal_manage")
    threads=GuestThread.objects.select_related("member").prefetch_related("entries").order_by("-updated")
    term = request.GET.get("q","").strip()[:100]
    if term:
        query=Q(member__identity__icontains=term)|Q(topic__icontains=term)
        if term.isascii() and term.isdigit() and len(term)<=10:
            query |= Q(pk=term)
        threads=threads.filter(query)
    return render(request,"member/manage.html",dict(chief=role==CHIEF,site=config(), query=urlencode({"q":term}),
        optional=[(k,TITLES[k]) for k in OPTIONAL], ratings=DishRating.objects.select_related("dish").order_by("-updated")[:50],threads=Paginator(threads,20).get_page(request.GET.get("page")),
        events=HallEvent.objects.filter(published=True,starts__gte=timezone.now()).prefetch_related("eventseat_set__member")))


@never_cache
def export(request):
    m=current(request)
    if not m:
        return redirect("member_login")
    data={"profile":{k:getattr(m,k) for k in ("identity","phone","name","birthday","wishes","basket","joined")},
          "visits":list(m.visits.values("visit__visit_date","visit__status","visit__guests","review","score")),
          "favorites":list(m.favorites.values_list("name",flat=True)),
          "messages":list(GuestMessage.objects.filter(thread__member=m).values("text","created","staff")),
          "gifts":list(m.gifts.values("title","expires","used_at"))}
    return JsonResponse(data,json_dumps_params={"ensure_ascii":False,"indent":2},
                        headers={"Content-Disposition":'attachment; filename="my-muller.json"'})
