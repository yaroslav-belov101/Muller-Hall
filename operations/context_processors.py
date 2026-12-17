from .models import BookingNotice, GuestRequest
from .roles import staff_role


def staff_context(request):
    user = getattr(request, "user", None)
    if not (user and user.is_authenticated and user.is_staff):
        return {}
    context = {"staff_role": ("Главный администратор (система)" if user.is_superuser
                              else staff_role(user) or "Должность не назначена")}
    if user.has_perm("operations.view_guestrequest"):
        context["nav_new_count"] = GuestRequest.objects.regular().filter(status=GuestRequest.Status.NEW).count()
    if user.has_perm("operations.view_bookingnotice"):
        context["nav_notice_count"] = BookingNotice.objects.exclude(read_by=user).count()
    return context
