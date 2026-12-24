import csv
from urllib.parse import urlencode
from datetime import timedelta

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import F, Count
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from django.utils import timezone

from .booking import business_date
from .crm_reports import SEGMENTS, SORTS, profiles, filter_profiles, possible_duplicates, totals
from .db_transactions import operational_write
from .models import BookingNotice, ChangeLog, Customer, GuestRequest
from .request_common import log_change, staff_perm_required
from .roles import ADMIN, CHIEF, staff_role


def crm_response(response):
    # Send only the origin so same-site form POSTs retain a valid Origin without exposing search terms.
    response["Referrer-Policy"] = "strict-origin"
    return response


def manager(user):
    return staff_role(user) in (ADMIN, CHIEF)


@never_cache
@staff_perm_required("operations.view_customer")
@require_http_methods(["GET", "POST"])
def customer_list(request):
    if not manager(request.user):
        raise PermissionDenied
    # The current UI sends personal search terms in the POST body, never in the address bar.
    # Honor legacy GET URLs for compatibility, but avoid putting those terms in pagination links.
    values = request.POST if request.method == "POST" else request.GET
    q = values.get("q", "").strip()[:180]
    subset = values.get("filter", "")
    subset = subset if subset in dict(SEGMENTS) else ""
    sort = values.get("sort", "recent")
    sort = sort if sort in dict(SORTS) else "recent"
    service = values.get("service", "")
    service = service if service in GuestRequest.Service.values else ""
    today = business_date()
    base = profiles(today)
    qs = filter_profiles(base, today=today, subset=subset, query=q, sort=sort, service=service)
    page = Paginator(qs, 25).get_page(values.get("page"))
    return crm_response(render(request, "operations/customer_list.html", {
        "page": page, "q": q, "subset": subset, "sort": sort, "service": service,
        "segments": SEGMENTS, "sorts": SORTS, "services": GuestRequest.Service.choices,
        "metrics": totals(base, today), "today": today,
        "can_export": staff_role(request.user) == CHIEF and request.user.has_perm("operations.view_analytics"),
    }))


@never_cache
@staff_perm_required("operations.view_customer")
@require_GET
def customer_segments_export(request):
    if staff_role(request.user) != CHIEF or not request.user.has_perm("operations.view_analytics"):
        raise PermissionDenied
    today = business_date()
    metrics = totals(profiles(today), today)
    response = HttpResponse("\ufeff", content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="crm-segments.csv"'
    writer = csv.writer(response, delimiter=";")
    writer.writerow(["Дата среза", today.isoformat()])
    writer.writerow(["Показатель", "Карточек"])
    for key, label in [
        ("total", "Всего карточек"),
        ("repeat", "Два и более завершённых посещений"),
        ("first", "Одно завершённое посещение"),
        ("new", "Без завершённых посещений"),
        ("inactive", "Последний датированный визит 90+ дней назад, без открытых заявок на сегодня и позже"),
        ("upcoming", "Открытые заявки на сегодня и позже"),
        ("favorite", "Отмеченные сотрудником"),
        ("regular", "Два и более завершённых либо отметка сотрудника"),
    ]:
        writer.writerow([label, metrics[key]])
    writer.writerow(["Только сохранённая история; карточка по номеру не равна уникальному человеку. Сегменты могут пересекаться."])
    return crm_response(response)


class CustomerForm(forms.ModelForm):
    version = forms.CharField(widget=forms.HiddenInput())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in ("preferred_seating", "preferred_service"):
            choices = self.fields[field].choices
            self.fields[field].choices = [("", "Не указано")] + [(value, label) for value, label in choices if value]

    class Meta:
        model = Customer
        fields = ["favorite", "preferred_seating", "preferred_service", "note"]
        widgets = {"note": forms.Textarea(attrs={"rows": 4, "placeholder": "Например, предпочитает стол у окна"})}


@never_cache
@staff_perm_required("operations.view_customer")
@require_http_methods(["GET", "POST"])
def customer_detail(request, pk):
    if not manager(request.user):
        raise PermissionDenied
    can_change = request.user.has_perm("operations.change_customer")
    form = None
    status_code = 200
    if request.method == "POST":
        if not can_change:
            raise PermissionDenied
        with operational_write():
            # Recheck the actor after acquiring the same gate used by role changes.
            actor = get_object_or_404(get_user_model(), pk=request.user.pk)
            if not manager(actor) or not actor.has_perm("operations.change_customer") or not actor.has_perm("operations.view_customer"):
                raise PermissionDenied
            item = get_object_or_404(Customer.objects.select_for_update(), pk=pk)
            if not item.visits.regular().exists():
                from django.http import Http404
                raise Http404
            action = request.POST.get("action", "save")
            if request.POST.get("version") != item.updated_at.isoformat():
                messages.error(request, "Карточка уже изменена. Повторите правку на актуальных данных.")
                status_code = 409
            elif action == "clear":
                if request.POST.get("confirm_clear") != "1":
                    messages.error(request, "Подтвердите очистку предпочтений.")
                    status_code = 400
                else:
                    item.favorite = False
                    item.preferred_seating = item.preferred_service = item.note = ""
                    item.save(update_fields=["favorite", "preferred_seating", "preferred_service", "note", "updated_at"])
                    # Do not log former preference values, names or contact data.
                    log_change(request, None, ChangeLog.Action.UPDATED, f"CRM: очищены предпочтения карточки №{item.pk}")
                    messages.success(request, "Предпочтения очищены. История заявок сохранена.")
                    return crm_response(redirect("customer_detail", pk=pk))
            elif action == "save":
                form = CustomerForm(request.POST, instance=item)
                if form.is_valid():
                    item = form.save()
                    log_change(request, None, ChangeLog.Action.UPDATED, f"CRM: обновлена карточка гостя №{item.pk}")
                    messages.success(request, "Карточка гостя сохранена.")
                    return crm_response(redirect("customer_detail", pk=pk))
            else:
                status_code = 400
                messages.error(request, "Неизвестное действие.")
    today = business_date()
    customer = get_object_or_404(profiles(today), pk=pk)
    if form is None:
        form = CustomerForm(instance=customer, initial={"version": customer.updated_at.isoformat()})
    history = customer.visits.regular()
    status = request.GET.get("status", "")
    status = status if status in GuestRequest.Status.values else ""
    service = request.GET.get("service", "")
    service = service if service in GuestRequest.Service.values else ""
    filtered = history
    if status:
        filtered = filtered.filter(status=status)
    if service:
        filtered = filtered.filter(service=service)
    page = Paginator(filtered.select_related("table").order_by(
        F("visit_date").desc(nulls_last=True), F("visit_time").desc(nulls_last=True), "-created_at", "-pk"), 25).get_page(request.GET.get("page"))
    completed = history.filter(status="completed").order_by().values("service").annotate(n=Count("pk")).order_by("-n", "service")
    labels = dict(GuestRequest.Service.choices)
    service_history = [{"label": labels.get(row["service"], "Неизвестная услуга"), "count": row["n"]} for row in completed]
    candidates = list(possible_duplicates(customer, today)[:11])
    return crm_response(render(request, "operations/customer_detail.html", {
        "customer": customer, "form": form, "page": page, "can_change": can_change,
        "status": status, "service": service, "statuses": GuestRequest.Status.choices,
        "services": GuestRequest.Service.choices, "querystring": urlencode({k: v for k, v in (("status", status), ("service", service)) if v}),
        "service_history": service_history, "candidates": candidates[:10], "more_candidates": len(candidates) > 10,
        "today": today,
    }, status=status_code))


@never_cache
@staff_perm_required("operations.view_bookingnotice")
@require_GET
def notifications(request):
    notices = BookingNotice.objects.select_related("request")
    unread_ids = notices.exclude(read_by=request.user).values_list("pk", flat=True)
    unread = set(unread_ids)
    subset = request.GET.get("filter", "")
    if subset == "unread":
        notices = notices.exclude(read_by=request.user)
    page = Paginator(notices, 30).get_page(request.GET.get("page"))
    for entry in page:
        entry.unread = entry.pk in unread
    now = timezone.now()
    overdue = GuestRequest.objects.regular().filter(status="new", created_at__lte=now - timedelta(minutes=30)).count()
    return render(request, "operations/notifications.html", {
        "page": page, "unread_count": len(unread), "subset": subset,
        "querystring": "filter=unread" if subset == "unread" else "", "overdue": overdue,
    })


@never_cache
@staff_perm_required("operations.view_bookingnotice")
@require_POST
def notice_read(request, pk):
    notice = get_object_or_404(BookingNotice, pk=pk)
    notice.read_by.add(request.user)
    return redirect("notifications")


@never_cache
@staff_perm_required("operations.view_bookingnotice")
@require_POST
def notice_read_all(request):
    # Snapshot all outstanding notices; new events arriving later remain unread.
    ids = list(BookingNotice.objects.exclude(read_by=request.user).values_list("pk", flat=True))
    through = BookingNotice.read_by.through
    through.objects.bulk_create([through(bookingnotice_id=pk, user_id=request.user.pk) for pk in ids],
                                ignore_conflicts=True, batch_size=500)
    messages.success(request, "Уведомления отмечены прочитанными.")
    return redirect("notifications")
