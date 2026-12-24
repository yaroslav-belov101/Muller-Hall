"""Member self-service and the staff guest desk."""
import io
import json
import os
from decimal import Decimal
from urllib.parse import urlsplit

import qrcode
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Avg, Count, F, Sum
from django.http import HttpResponse, Http404
from django.core import signing
from django.conf import settings
from django.middleware.csrf import rotate_token
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_GET

from . import service_orders as orders, public_views, waitlist
from .db_transactions import operational_write
from .member_auth import current, Profile
from .menu_operations import PUBLISHED
from .club import club, settle, redeem, normalize, current_rules
from .models import ClubGift, ClubPromo, PromoUse
from .ratelimit import hit
from datetime import date
from .models import (MemberVisit, MemberWait, Member, ClubReceipt, ClubRules, MenuItem,
                     GuestCall, HallTable)
from .roles import staff_role, CHIEF, ADMIN, WAITER, BARTENDER

MENU = MenuItem.objects.filter(PUBLISHED).select_related("section__group")
PUSH_HOSTS = {"fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com"}


def number(raw, low=1, high=2147483647):
    if not raw or not raw.isascii() or not raw.isdigit() or len(raw) > 10 or not low <= int(raw) <= high:
        raise ValueError("Проверьте числовые значения.")
    return int(raw)


def basket(member, strict=False):
    items = {str(i.pk): i for i in MENU.filter(pk__in=member.basket)}
    rows = []
    for key, saved in member.basket.items():
        item = items.get(key)
        ok = bool(item and item.price and not item.effective_stopped and str(item.price) == saved["price"]
                  and (item.stock_quantity is None or item.stock_quantity >= saved["qty"]))
        if strict and not ok:
            raise ValueError("Изменились цена или наличие. Удалите позицию и выберите её заново.")
        rows.append(dict(saved, key=key, ok=ok))
    return rows


def member_action(request, m):
    p = request.POST
    action = p.get("action")
    if action in ("set_password", "disable_password"):
        from .member_auth import change_password
        return change_password(request, m)
    if action == "invite" and settings.MULLER_LOCAL and current_rules().points_enabled:
        try:
            inviter = signing.loads(p.get("invite", "").strip(), salt="friend", max_age=30*86400)
        except signing.BadSignature:
            raise ValueError("Код недействителен или устарел.") from None
        if m.invited_by_id or inviter == m.pk or m.clubreceipt_set.exists() or not Member.objects.filter(pk=inviter, joined__lt=m.joined).exists():
            raise ValueError("Код доступен новому гостю до первой оплаты от участника, который зарегистрировался раньше.")
        m.invited_by_id = inviter
        m.save(update_fields=["invited_by"])
        return redirect("/my/club/")
    if action == "repeat_food":
        link = get_object_or_404(m.visits, visit_id=number(p.get("visit")), visit__status="completed")
        ticket = getattr(link.visit, "service_order", None)
        if not ticket or ticket.state == "void":
            raise ValueError("Заказ недоступен.")
        added = skipped = 0
        for line in ticket.lines.filter(state="served"):
            item = MENU.filter(pk=line.menu_item_id).first()
            key = str(line.menu_item_id)
            if not item or key in m.basket or len(m.basket)>=40 or not item.price or item.effective_stopped or (
                    item.stock_quantity is not None and item.stock_quantity < line.quantity):
                skipped += 1
                continue
            m.basket[key] = dict(name=item.name, price=str(item.price), qty=line.quantity)
            added += 1
        m.save(update_fields=["basket"])
        messages.info(request, f"Добавлено позиций по текущим ценам: {added}. Пропущено недоступных или повторных: {skipped}. Проверьте пожелания.")
        return redirect("/my/cart/")
    if action == "modifier":
        key = str(number(p.get("item")))
        if key not in m.basket:
            raise ValueError("Обновите корзину.")
        m.basket[key]["modifier"] = p.get("modifier","").strip()[:90]
        m.save(update_fields=["basket"])
        return redirect("/my/cart/")
    if action == "redeem":
        from .portal import config
        if "offers" in config().disabled:
            raise ValueError("Акции приостановлены.")
        if hit(f"club-redeem:{m.pk}", 600) > 10:
            raise ValueError("Повторите через 10 минут.")
        reward = redeem(m, p.get("code", ""))
        messages.success(request, f"Начислено баллов по промокоду: {reward.points}" if reward.points else "Подарок добавлен. Покажите карту администратору.")
        return redirect("/my/club/")
    if action in ("logout", "delete", "all"):
        if action == "delete":
            if p.get("confirm") != "yes":
                raise ValueError("Подтвердите удаление.")
            m.delete()
        elif action == "all":
            m.generation += 1
            m.subscription = {}
            m.save(update_fields=["generation", "subscription"])
        device = request.session.pop("guest_device", None)
        if device and action != "delete":
            m.devices.filter(pk=device).update(revoked=True)
        request.session.pop("verified_at", None)
        request.session.pop("member", None)
        request.session.pop("generation", None)
        request.session.cycle_key()
        rotate_token(request)
        return redirect("home")
    if action in ("push", "unpush"):
        sub = {}
        if action == "push":
            try:
                sub = json.loads(p.get("subscription", "")[:4096])
                url = urlsplit(sub["endpoint"])
                if (url.scheme != "https" or url.netloc not in PUSH_HOSTS or
                        not all(isinstance(sub["keys"][k], str) for k in ("auth", "p256dh"))):
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                raise ValueError("Этот push-сервис пока не поддерживается.") from None
        m.subscription = sub
        m.save(update_fields=["subscription"])
        return redirect("/my/profile/")
    if action in ("favorite", "add", "remove", "more", "less"):
        key = str(number(p.get("item")))
        if action == "remove":
            m.basket.pop(key, None)
        else:
            item = get_object_or_404(MENU, pk=key)
            if action == "favorite":
                if m.favorites.filter(pk=key).exists():
                    m.favorites.remove(item)
                else:
                    m.favorites.add(item)
                return redirect("/menu/#dish-" + key)
            current = m.basket.get(key, {})
            if action in ("less", "more"):
                if not current or current["price"] != str(item.price) or current["name"] != item.name:
                    raise ValueError("Обновите корзину и выберите блюдо заново.")
                qty = current["qty"] + (1 if action == "more" else -1)
                if qty < 1:
                    raise ValueError("Для удаления блюда нажмите «Убрать».")
            else:
                qty = current.get("qty", 0) + number(p.get("qty", "1"), 1, 99)
            if (not item.price or item.effective_stopped or qty > 99 or
                    (item.stock_quantity is not None and qty > item.stock_quantity) or
                    (len(m.basket) >= 40 and key not in m.basket)):
                raise ValueError("Позиция или количество недоступны.")
            m.basket[key] = dict(name=item.name, price=str(item.price), qty=qty, modifier=current.get("modifier",""))
        m.save(update_fields=["basket"])
        return redirect("/menu/#dish-" + key if action == "add" else "/my/cart/")
    link = get_object_or_404(m.visits.select_related("visit"), visit_id=number(p.get("visit")))
    visit = link.visit
    if action == "review" and visit.status == "completed" and not link.score:
        link.score = number(p.get("score"), 1, 5)
        link.review = p.get("review", "").strip()[:800]
        link.save(update_fields=["score", "review"])
        messages.success(request, "Спасибо за отзыв!")
        return redirect("/my/reviews/")
    if visit.status not in ("confirmed", "in_progress") or action not in dict(GuestCall.TYPES):
        raise ValueError("Действие недоступно для этого визита.")
    live = orders.visit_live(visit)
    if action=="other" and not p.get("note","").strip():
        raise ValueError("Добавьте текст просьбы.")
    if action in ("bill","waiter","extend","other","napkins","cutlery","water","split") and not live:
        raise ValueError("Вызов доступен после посадки.")
    if action in ("here", "late") and (live or visit.visit_date != orders.business_date()):
        raise ValueError("Сообщить можно в день визита до посадки.")
    if visit.calls.filter(kind=action, handled=None).exists():
        raise ValueError("Обращение уже отправлено.")
    rows = []
    if action == "food":
        if not m.basket or visit.shift_state == "bill" or (not live and visit.status != "confirmed"):
            raise ValueError("Выберите блюда и подтверждённый визит.")
        rows = basket(m, True)
        m.basket = {}
        m.save(update_fields=["basket"])
    GuestCall.objects.create(visit=visit, kind=action, items=rows, note=p.get("note", "")[:200])
    messages.success(request, "Заказ отправлен на проверку." if action == "food" else "Сообщение отправлено сотруднику.")
    return redirect(f"/my/bookings/{visit.pk}/")


@never_cache
@require_http_methods(["GET", "POST"])
def home(request,key="home",pk=None):
    from . import portal
    m = current(request)
    if not m:
        if key in portal.TITLES and request.method=="GET" and len(request.get_full_path())<=1000:
            request.session["guest_destination"]=request.get_full_path()
        return redirect("member_login")
    if key not in portal.TITLES or (pk is not None and key not in ("menu","bookings","orders")):
        raise Http404
    form = Profile(instance=m)
    if request.method == "POST" and not request.POST.get("portal"):
        try:
            with operational_write():
                m = current(request)
                if not m:
                    raise PermissionDenied
                if request.POST.get("action") != "profile":
                    response = member_action(request, m)
                    if key in ("menu","favorites","home") and request.POST.get("action") in ("favorite","add") and response.url.startswith("/menu/") and request.POST.get("inside"):
                        if request.POST.get("action")=="add":
                            messages.success(request,"Блюдо добавлено в корзину.")
                        return redirect(request.path)
                    return response
                form = Profile(request.POST, request.FILES, instance=m)
                if form.is_valid():
                    if form.cleaned_data["clear_photo"]:
                        m.avatar = b""
                    elif form.cleaned_data["photo"]:
                        m.avatar = form.cleaned_data["photo"]
                    form.save()
                    messages.success(request, "Профиль сохранён.")
                    return redirect("/my/profile/")
        except ValueError as exc:
            messages.error(request, str(exc))
            action = request.POST.get("action")
            section = "visits"
            if action in ("set_password", "disable_password"):
                section = "credentials"
            elif action in ("push", "unpush", "delete"):
                section = "profile"
            elif action in ("redeem", "invite"):
                section = "offers" if action=="redeem" else "club"
            elif action in ("more", "less", "modifier", "food", "add", "remove"):
                section = "cart"
            elif action in ("review", "repeat_food"):
                section = "history"
            return redirect("/my/" + {"credentials":"settings/#credentials","visits":"bookings/","history":"reviews/"}.get(section,section+"/"))
    active, past, bookable = [], [], []
    links = m.visits.select_related("visit__table", "visit__service_order", "clubreceipt").prefetch_related(
        "visit__calls", "visit__service_order__lines").order_by("visit__visit_date", "visit__visit_time")
    for link in links:
        v = link.visit
        link.url = public_views.status_url(v)
        link.live = orders.visit_live(v)
        link.today = v.visit_date == orders.business_date()
        ticket = getattr(v, "service_order", None)
        if ticket and ticket.state != "void":
            link.lines = [l for l in ticket.lines.all() if l.state not in ("void", "draft")]
            link.total = sum(l.subtotal for l in link.lines)
        if v.status in ("completed", "cancelled"):
            past.append(link)
        else:
            active.append(link)
            if (v.status == "confirmed" or link.live) and v.shift_state != "bill":
                bookable.append(v)
    rows = basket(m)
    waiting = [(w.entry, waitlist.status_url(w.entry)) for w in MemberWait.objects.filter(
        member=m, entry__status="waiting").select_related("entry")]
    from django.conf import settings
    today = timezone.localdate()
    offers = ClubPromo.objects.filter(public=True, active=True, expires__gte=today).exclude(
        uses__member=m).annotate(used=Count("uses")).filter(used__lt=F("limit")).order_by("expires")
    return portal.show(request, dict(
        offers=offers, gifts=m.gifts.filter(used_at=None, expires__gte=today).order_by("expires"),
        used_gifts=m.gifts.exclude(used_at=None).order_by("-used_at")[:20], local_demo=settings.MULLER_LOCAL, m=m, form=form, active=active, past=past[::-1],
        invite_code=signing.dumps(m.pk, salt="friend"), waiting=waiting, bookable=bookable, club=club(m), favorites=MENU.filter(pk__in=m.favorites.all()),
        rewards=PromoUse.objects.filter(member=m).select_related("promo").order_by("-created")[:50],
        ledger=ClubReceipt.objects.filter(member=m).order_by("-created")[:50], rows=rows, total=sum(Decimal(r["price"]) * r["qty"] for r in rows), push_key=os.getenv("VAPID_PUBLIC_KEY", "")), "profile" if form.errors else key, pk)


def expiry(data):
    try:
        day = date.fromisoformat(data.get("expires", ""))
    except ValueError:
        raise ValueError("Укажите дату окончания.") from None
    if day < timezone.localdate():
        raise ValueError("Дата окончания уже прошла.")
    return day


def card_holder(token):
    try:
        pk, generation = signing.loads(token, salt="club-card-v1", max_age=300)
    except signing.BadSignature:
        raise ValueError("Карта устарела. Попросите гостя обновить QR-код.") from None
    return get_object_or_404(Member, pk=pk, generation=generation)


def handle(request, manager, chief):
    p = request.POST
    action = p.get("action")
    if action in ("rules", "gift", "new_promo", "stop_promo", "issue_gift") and not chief:
        raise PermissionDenied
    if action in ("issue_gift", "use_gift"):
        if not manager:
            raise PermissionDenied
        holder = card_holder(p.get("card", ""))
        if action == "use_gift":
            updated = holder.gifts.filter(pk=number(p.get("gift_id")), used_at=None,
                expires__gte=timezone.localdate()).update(used_at=timezone.now(), used_by=request.user)
            if not updated:
                raise ValueError("Подарок уже выдан или недоступен.")
        else:
            title = p.get("title", "").strip()
            if not current_rules().gifts_enabled or not 1 <= len(title) <= 140:
                raise ValueError("Проверьте название и настройки подарков.")
            ClubGift.objects.create(member=holder, title=title, expires=expiry(p), issued_by=request.user)
        return
    if action == "new_promo" and chief:
        code = normalize(p.get("code", ""))
        expires = expiry(p)
        if ClubPromo.objects.filter(code=code).exists():
            raise ValueError("Код уже существует.")
        rules = current_rules()
        title = p.get("title", "").strip()
        public = bool(p.get("public"))
        if not rules.promos_enabled or (public and not rules.offers_enabled):
            raise ValueError("Включите промокоды и выбранный тип акции.")
        if title:
            if not rules.gifts_enabled or len(title) > 140:
                raise ValueError("Проверьте название и настройки подарков.")
            points = 0
        else:
            if not rules.points_enabled or public:
                raise ValueError("Укажите подарок для акции или включите баллы.")
            points = number(p.get("points"),1,10000)
        ClubPromo.objects.create(code=code, expires=expires, points=points, gift_title=title, public=public,
                                 limit=number(p.get("limit"),1,100000))
        return
    if action == "stop_promo" and chief:
        ClubPromo.objects.filter(pk=number(p.get("promo"))).update(active=False)
        return
    if action == "gift" and chief:
        if not current_rules().points_enabled:
            raise ValueError("Сначала включите баллы.")
        every = number(p.get("every"),0,1000)
        points = number(p.get("points"),0,10000)
        if bool(every) != bool(points):
            raise ValueError("Для отключения подарков укажите два нуля.")
        ClubRules.objects.update_or_create(pk=1, defaults=dict(gift_every=every, gift_points=points))
        return
    if action == "rules" and chief:
        values = {key: key in p for key in ("points_enabled", "promos_enabled", "offers_enabled", "gifts_enabled")}
        values["cashback"] = number(p.get("cashback", "0"), 0, 100)
        ClubRules.objects.update_or_create(pk=1, defaults=values)
        return
    if action == "receipt" and manager:
        link = get_object_or_404(MemberVisit, pk=number(p.get("link")), visit__status="completed")
        if not p.get("paid_confirm") or ClubReceipt.objects.filter(link=link).exists():
            raise ValueError("Подтвердите оплату один раз.")
        settle(link, number(p.get("amount"), 1, 10000000), number(p.get("spent", "0"), 0), actor=request.user)
        return
    call = get_object_or_404(GuestCall, pk=number(p.get("call")), handled=None)
    visit = call.visit
    if not orders.may_view(request.user, visit):
        raise PermissionDenied
    if action=="take" and call.kind!="food" and not call.taken:
        call.actor=request.user
        call.taken=timezone.now()
        call.save()
        return
    if action not in ("decline", "accept"):
        raise ValueError("Неизвестное действие.")
    if action == "accept" and call.kind == "food":
        if not orders.visit_live(visit) or visit.shift_state != "seated":
            raise ValueError("Предзаказ можно принять после посадки.")
        ticket, _ = orders.open_ticket(visit, request.user)
        for row in call.items:
            item = MENU.filter(pk=row["key"]).first()
            if not item or str(item.price) != row["price"] or item.name != row["name"]:
                raise ValueError("Меню изменилось. Согласуйте новый заказ с гостем.")
            line = orders.add_line(ticket, request.user, item, row["qty"], 0)
            line.kitchen_note = " · ".join(filter(None,[row.get("modifier"),call.note]))[:300]
            line.save(update_fields=["kitchen_note"])
    call.actor = request.user
    call.declined = action == "decline"
    call.handled = timezone.now()
    call.save()


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def desk(request):
    role = staff_role(request.user)
    if role not in (ADMIN, CHIEF, WAITER, BARTENDER):
        raise PermissionDenied
    manager = orders.is_manager(request.user)
    if request.method == "POST":
        try:
            with operational_write():
                handle(request, manager, role == CHIEF)
            messages.success(request, "Готово.")
            if request.POST.get("action") in ("issue_gift", "use_gift"):
                from urllib.parse import urlencode
                return redirect("/staff/guests/?" + urlencode({"card":request.POST["card"]}) + "#holder")
        except ValueError as exc:
            messages.error(request, str(exc))
        return redirect("member_desk")
    calls = [c for c in GuestCall.objects.filter(handled=None).exclude(
        visit__status__in=["completed", "cancelled"]).select_related("visit__table").order_by("created")
        if orders.may_view(request.user, c.visit)]
    if request.GET.get("count") == "1":
        from django.http import JsonResponse
        return JsonResponse({"count": len(calls)})
    from django.conf import settings
    context = dict(calls=calls, demo=settings.MULLER_LOCAL, manager=manager, chief=role == CHIEF)
    if manager:
        if role == CHIEF:
            context["promos"] = ClubPromo.objects.annotate(used=Count("uses")).order_by("-active", "-created")
        card = request.GET.get("card")
        if card:
            try:
                pk, generation = signing.loads(card, salt="club-card-v1", max_age=300)
            except signing.BadSignature:
                messages.error(request, "Карта устарела. Попросите гостя обновить QR-код.")
                return redirect("member_desk")
            holder = get_object_or_404(Member, pk=pk, generation=generation)
            context.update(card_token=card, available=holder.gifts.filter(used_at=None, expires__gte=timezone.localdate()),
                           card=club(holder), card_name=holder.name or "Гость",
                           card_visits=holder.visits.filter(visit__status="completed", clubreceipt=None).values_list("visit_id", flat=True))
        done = MemberVisit.objects.filter(visit__status="completed")
        context.update(unpaid=done.filter(clubreceipt=None).select_related("visit").order_by("-visit__visit_date")[:100],
            reviews=done.filter(score__isnull=False).select_related("visit").order_by("score", "-pk")[:50],
            stats=done.aggregate(avg=Avg("score"), count=Count("score"), visitors=Count("member", distinct=True)),
            repeat=done.values("member").annotate(n=Count("id")).filter(n__gt=1).count(),
            response=GuestCall.objects.filter(handled__isnull=False).aggregate(avg=Avg(F("handled") - F("created")))["avg"],
            rules=ClubRules.objects.filter(pk=1).first() or ClubRules(),
            tables=HallTable.objects.filter(is_active=True, online_service__gt=""))
    return render(request, "member/desk.html", context)


@never_cache
@login_required
@require_GET
def qr(request, pk):
    if not orders.is_manager(request.user):
        raise PermissionDenied
    get_object_or_404(HallTable, pk=pk, is_active=True)
    return qr_response(request.build_absolute_uri(f"/my/table/{pk}/"))


@never_cache
@require_GET
def card(request):
    m = current(request)
    if not m:
        raise Http404
    token = signing.dumps([m.pk, m.generation], salt="club-card-v1")
    return qr_response(request.build_absolute_uri("/staff/guests/?card=" + token))


def qr_response(url):
    buf = io.BytesIO()
    qrcode.make(url).save(buf, format="PNG")
    return HttpResponse(buf.getvalue(), content_type="image/png")


@never_cache
@require_GET
def table(request, pk):
    t = get_object_or_404(HallTable, pk=pk, is_active=True)
    m = current(request)
    if m:
        for link in m.visits.filter(visit__table=t).select_related("visit"):
            if orders.visit_live(link.visit):
                return redirect(f"/my/bookings/{link.visit_id}/")
    return render(request, "member/table.html", {"table": t})


@require_GET
def worker(request):
    from django.conf import settings
    return HttpResponse((settings.BASE_DIR / "static/site/member-sw.js").read_bytes(),
                        content_type="application/javascript", headers={"Cache-Control": "no-cache"})


@require_GET
def saved_menu(request):
    """Standalone public snapshot. Never include a session, CSRF token or personal data."""
    items = MENU.order_by("section__group__position", "section__position", "position").values(
        "name", "price", "description", "section__title", "allergens")
    return render(None, "member/snapshot.html", {"items": list(items), "now": timezone.localtime()})


@never_cache
@require_GET
def updates(request):
    from django.http import JsonResponse
    from .member_auth import digest
    member = current(request)
    if not member:
        return JsonResponse({}, status=401)
    statuses = list(member.visits.order_by("pk").values_list("visit_id", "visit__status",
        "visit__shift_state", "visit__visit_time", "visit__visit_date", "visit__service_order__revision",
        "clubreceipt__id"))
    calls = list(GuestCall.objects.filter(visit__membership__member=member).order_by("-pk").values_list("pk", "handled", "taken")[:25])
    bonuses = member.bonuses.order_by("-pk").values_list("pk",flat=True).first()
    gifts = member.gifts.filter(used_at=None, expires__gte=timezone.localdate()).values_list("pk", flat=True)
    return JsonResponse({"revision": digest(str([member.pk, statuses, calls, bonuses, list(gifts),
        member.guestthread_set.order_by("-updated").values_list("updated",flat=True).first(),
        ClubRules.objects.filter(pk=1).values().first(), ClubPromo.objects.filter(active=True).aggregate(n=Count("pk"), ids=Sum("pk"))]))})
