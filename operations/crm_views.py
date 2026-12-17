from django import forms
from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Max, OuterRef, Q, Subquery
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from django.utils import timezone
from datetime import timedelta

from .booking import business_date
from .models import BookingNotice, ChangeLog, Customer, GuestRequest
from .views import log_change, staff_perm_required
from .customer_key import customer_key


def profiles():
    latest = GuestRequest.objects.filter(customer_id=OuterRef("pk")).order_by("-created_at", "-pk")
    return Customer.objects.annotate(
        guest_name=Subquery(latest.values("name")[:1]), guest_phone=Subquery(latest.values("phone")[:1]),
        total_visits=Count("visits"), completed=Count("visits", filter=Q(visits__status="completed")),
        last_visit=Max("visits__visit_date", filter=Q(visits__status="completed")),
        last_request=Max("visits__created_at"),
    ).filter(total_visits__gt=0)


@never_cache
@staff_perm_required("operations.view_customer")
@require_GET
def customer_list(request):
    q = request.GET.get("q", "").strip()[:180]
    subset = request.GET.get("filter", "")
    qs = profiles().order_by("-favorite", "-last_request", "pk")
    if subset == "regular":
        qs = qs.filter(Q(favorite=True) | Q(completed__gte=2))
    if q:
        key = customer_key(q)
        text = q.casefold().replace("ё", "е")
        digits = "".join(c for c in q if c.isdecimal())
        qs = [row for row in qs if (key and row.key == key)
              or text in (row.guest_name or "").casefold().replace("ё", "е")
              or (digits and digits in "".join(c for c in (row.guest_phone or "") if c.isdecimal()))]
    page = Paginator(qs, 25).get_page(request.GET.get("page"))
    query = request.GET.copy()
    query.pop("page", None)
    all_profiles = profiles()
    return render(request, "operations/customer_list.html", {
        "page": page, "q": q, "subset": subset, "querystring": query.urlencode(),
        "total": all_profiles.count(),
        "regular": all_profiles.filter(Q(favorite=True) | Q(completed__gte=2)).count(),
    })


class CustomerForm(forms.ModelForm):
    version = forms.CharField(widget=forms.HiddenInput())

    class Meta:
        model = Customer
        fields = ["favorite", "note"]
        widgets = {"note": forms.Textarea(attrs={"rows": 4, "placeholder": "Например, предпочитает стол у окна"})}


@never_cache
@staff_perm_required("operations.view_customer")
@require_http_methods(["GET", "POST"])
def customer_detail(request, pk):
    can_change = request.user.has_perm("operations.change_customer")
    if request.method == "POST":
        from django.core.exceptions import PermissionDenied
        if not can_change:
            raise PermissionDenied
        with transaction.atomic():
            item = get_object_or_404(Customer.objects.select_for_update(), pk=pk)
            # Multiple requests may join the same customer, so use a separate query for existence.
            if request.POST.get("version") != item.updated_at.isoformat():
                messages.error(request, "Карточка уже изменена. Повторите правку на актуальных данных.")
            else:
                form = CustomerForm(request.POST, instance=item)
                if form.is_valid():
                    item = form.save()
                    log_change(request, None, ChangeLog.Action.UPDATED, f"CRM: обновлена карточка гостя №{item.pk}")
                    messages.success(request, "Карточка гостя сохранена.")
                    return redirect("customer_detail", pk=pk)
    customer = get_object_or_404(profiles(), pk=pk)
    if request.method != "POST" or "form" not in locals():
        form = CustomerForm(instance=customer, initial={"version": customer.updated_at.isoformat()})
    page = Paginator(customer.visits.select_related("table").order_by("-created_at", "-pk"), 25).get_page(request.GET.get("page"))
    return render(request, "operations/customer_detail.html", {
        "customer": customer, "form": form, "page": page, "can_change": can_change,
    })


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
