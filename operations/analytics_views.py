import csv

from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .analytics import SERVICES, build_report, parse_period
from .booking import business_date
from .views import staff_perm_required


def report_context(request):
    now = timezone.now()
    period = parse_period(request.GET, now)
    return build_report(period, now)


@never_cache
@staff_perm_required("operations.view_analytics")
@require_GET
def analytics(request):
    context = {"service_choices": SERVICES.items(), "today": business_date(),
               "filter_from": request.GET.get("date_from", ""), "filter_to": request.GET.get("date_to", ""),
               "filter_service": request.GET.get("service", "")}
    try:
        report = report_context(request)
    except ValueError as exc:
        return render(request, "operations/analytics.html", {**context, "error": str(exc)}, status=400)
    p = report["period"]
    return render(request, "operations/analytics.html", {**context, "report": report,
        "filter_from": p.start.isoformat(), "filter_to": p.end.isoformat(), "filter_service": p.service})


def safe_cell(value):
    # В том числе пробельные символы перед формулой. Не изменяем числовые метрики.
    if isinstance(value, str) and (value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@"))):
        return "'" + value
    return value


@never_cache
@staff_perm_required("operations.view_analytics")
@require_GET
def export(request):
    try:
        r = report_context(request)
    except ValueError as exc:
        return HttpResponse(str(exc), content_type="text/plain; charset=utf-8", status=400)
    p, c = r["period"], r["counts"]
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="muller-analytics-{p.start}-{p.end}.csv"'
    response.write("\ufeff")
    writer = csv.writer(response, delimiter=";")
    def write(*cells):
        writer.writerow([safe_cell(cell) for cell in cells])
    write("Muller Hall — аналитика", p.start, p.end)
    write("Услуга", SERVICES.get(p.service, "Все"))
    write("Смена", "04:00–04:00")
    write("Показатель", "Значение")
    for title, val in (
        ("Бронирования по дате визита", c["bookings"]), ("Завершённые посещения (включая без брони)", c["completed"]),
        ("Гостей по завершённым записям", c["guests"]), ("Завершённые визиты без брони", c["walkins"]),
        ("Отменённые бронирования", c["cancelled"]), ("Доля отмен, %", r["cancel_rate"]),
        ("Поступившие заявки по дате создания", c["incoming"]), ("С согласия на сайте", c["online"]),
        ("Поступившие без даты визита", c["undated"]), ("Связанные CRM-карточки", c["unique_customers"]),
        ("Повторные CRM-карточки", c["repeat_customers"]), ("Доля повторных, %", r["repeat_rate"]),
        ("Медиана до первого действия, мин", r["response_median"]), ("Заявки сайта с действием", c["responded"]),
        ("Завершённые визиты в предыдущем периоде", r["previous_completed"]),
        ("Плановые ресурсо-часы", r["planned_hours"]), ("Доступные ресурсо-часы по текущей схеме", r["capacity_hours"]),
        ("Плановая загрузка, %", r["planned_rate"]), ("Зарегистрированные ресурсо-часы", r["actual_hours"]),
        ("Начало регистрации", timezone.localtime(r["tracking_start"]).isoformat() if r["tracking_start"] else None),
        ("Незакрытые интервалы в отчёте", r["open_count"]),
        ("План: без активного ресурса", r["quality"]["unassigned"]), ("План: без времени", r["quality"]["missing_time"]),
        ("План: без длительности (120 мин)", r["quality"]["default_duration"]), ("План: вне графика", r["quality"]["outside"]),
    ):
        write(title, val)
    write()
    write("Дата смены", "Бронирования", "Завершённые", "Гости", "Отменённые", "Без брони", "План (ч)", "По отметкам (ч)")
    for row in r["days"]:
        write(*[row[k] for k in ("date", "bookings", "completed", "guests", "cancelled", "walkins", "planned", "actual")])
    write()
    write("Услуга", "Бронирования", "Завершённые", "Гости", "Отмены")
    for row in r["services"]:
        write(*[row[k] for k in ("name", "bookings", "completed", "guests", "cancelled")])
    write()
    write("Статус бронирования", "Количество")
    for row in r["statuses"]:
        write(row["name"], row["count"])
    write()
    write("Ресурс", "Активен в схеме", "План (ч)", "План (%)", "По отметкам (ч)")
    for row in r["tables"]:
        write(row["name"], "Да" if row["active"] else "Нет", row["planned"], row["rate"], row["actual"])
    write()
    write("Сотрудник", "Логин", "Назначено сейчас", "Завершено", "Отменено", "Действия по журналу")
    for row in r["staff"]:
        write(*[row[k] for k in ("name", "login", "bookings", "completed", "cancelled", "actions")])
    write()
    write("Пояснения", "План по текущей схеме, без отмен, пересечения объединены; без длительности 120 минут.")
    write("Пояснения", "Факт по отметкам смены с установки v24; незакрытые интервалы ограничены концом смены или текущим временем.")
    write("Пояснения", "Повторность по CRM-карточкам с минимум двумя завершёнными посещениями до конца периода.")
    write("Пояснения", "Действия из журнала не равны контакту с гостем; статистика по сохранённым данным.")
    return response
