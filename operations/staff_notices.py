"""Individual operational messages; read access is limited to the recipient."""
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from .models import StaffNotice
from .roles import staff_role


def notify_employee(recipient_id, message):
    if recipient_id is not None:
        StaffNotice.objects.create(recipient_id=recipient_id, message=str(message)[:255])


def own_notices(request):
    if not staff_role(request.user):
        raise PermissionDenied
    return StaffNotice.objects.filter(recipient=request.user)


@login_required
@never_cache
@require_GET
def personal_notices(request):
    notices = own_notices(request)
    unread = notices.filter(read_at__isnull=True).count()
    only_unread = request.GET.get("status") == "unread"
    if only_unread:
        notices = notices.filter(read_at__isnull=True)
    return render(request, "operations/staff_notices.html", {
        "page": Paginator(notices, 25).get_page(request.GET.get("page")),
        "unread": unread, "only_unread": only_unread,
        "querystring": "status=unread" if only_unread else "",
    })


@login_required
@never_cache
@require_GET
def personal_notice_count(request):
    return JsonResponse({"unread": own_notices(request).filter(read_at__isnull=True).count()})


@login_required
@never_cache
@require_POST
def personal_notice_read(request, pk):
    item = get_object_or_404(own_notices(request), pk=pk)
    StaffNotice.objects.filter(pk=item.pk, recipient=request.user, read_at__isnull=True).update(read_at=timezone.now())
    return redirect("personal_notices")


@login_required
@never_cache
@require_POST
def personal_notice_read_all(request):
    own_notices(request).filter(read_at__isnull=True).update(read_at=timezone.now())
    return redirect("personal_notices")
