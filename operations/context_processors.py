from .models import BookingNotice, GuestRequest, StaffNotice
from .roles import staff_role


def staff_context(request):
    user = getattr(request, "user", None)
    if not (user and user.is_authenticated and user.is_staff):
        return {}
    from .mfa import needs_factor
    if needs_factor(request, getattr(request, "staff_mfa_profile", None)):
        return {}
    role = staff_role(user)
    context = {"staff_role": ("Главный администратор (система)" if user.is_superuser
                              else role or "Должность не назначена"), "has_staff_role": bool(role)}
    if role:
        context["personal_unread_count"] = StaffNotice.objects.filter(recipient=user, read_at__isnull=True).count()
    if user.has_perm("operations.view_guestrequest"):
        context["nav_new_count"] = GuestRequest.objects.regular().filter(status=GuestRequest.Status.NEW).count()
    if user.has_perm("operations.view_bookingnotice"):
        context["nav_notice_count"] = BookingNotice.objects.exclude(read_by=user).count()
    return context
