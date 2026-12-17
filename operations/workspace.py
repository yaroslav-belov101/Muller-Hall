from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from .models import StaffShift, ShiftTable, HallTable, MenuItem
from .roles import staff_role, CHIEF, ADMIN, WAITER, BARTENDER

@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def workspace(request):
    role = staff_role(request.user)
    if not role:
        raise PermissionDenied
    manager = role in (CHIEF, ADMIN)
    if request.method == 'POST':
        action = request.POST.get('action')
        try:
            with transaction.atomic():
                if action == 'open':
                    StaffShift.objects.get_or_create(employee=request.user, ended_at=None)
                elif action == 'close':
                    shift = StaffShift.objects.select_for_update().filter(employee=request.user, ended_at=None).first()
                    if shift:
                        shift.assignments.filter(active=True).update(active=False)
                        shift.ended_at = timezone.now()
                        shift.save(update_fields=['ended_at'])
                elif action in ('assign', 'release') and manager:
                    shift = get_object_or_404(StaffShift.objects.select_for_update(), pk=request.POST.get('shift'), ended_at=None)
                    if staff_role(shift.employee) != WAITER:
                        raise PermissionDenied
                    table = get_object_or_404(HallTable, pk=request.POST.get('table'), is_active=True, kind__in=['table','zone'])
                    if action == 'assign':
                        ShiftTable.objects.get_or_create(shift=shift, table=table, active=True)
                    else:
                        shift.assignments.filter(table=table, active=True).update(active=False)
                else:
                    raise PermissionDenied
        except IntegrityError:
            messages.error(request, 'Стол уже закреплён или смена уже открыта. Обновите страницу.')
        except (ValueError, TypeError):
            messages.error(request, 'Некорректные данные.')
        return redirect('workspace')
    shift = StaffShift.objects.filter(employee=request.user, ended_at=None).first()
    shifts = StaffShift.objects.filter(ended_at=None).select_related('employee').prefetch_related('assignments__table') if manager else []
    return render(request, 'operations/workspace.html', {'role':role, 'manager':manager, 'shift':shift, 'shifts':shifts,
        'waiter_shifts':[s for s in shifts if staff_role(s.employee)==WAITER],
        'assignments':shift.assignments.filter(active=True).select_related('table') if shift else [],
        'tables':HallTable.objects.filter(is_active=True, kind__in=['table','zone']) if manager else [],
        'stopped':MenuItem.objects.filter(is_stopped=True).select_related('section') if role==BARTENDER else []})
