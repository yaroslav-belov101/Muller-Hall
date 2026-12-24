import csv

from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .analytics import SERVICES, build_report, parse_period
from .booking import business_date
from .request_common import staff_perm_required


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
    write("Архив не входит в оперативный отчёт; итоги после очистки доступны в помесячном отчёте.")
    if r["archive_overlap"]:
        write("Внимание: архив содержит данные за месяцы выбранного или предыдущего периода; дневная детализация может быть неполной.")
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
        ("План: заявки с закрытым ресурсом", r["quality"]["closed_resource"]),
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
    write("Пояснения", "План по текущей схеме и исключениям графика: закрытые ресурсы исключены, отмены не учитываются, пересечения объединены; без длительности 120 минут.")
    write("Пояснения", "Факт по отметкам смены с установки v24; незакрытые интервалы ограничены концом смены или текущим временем.")
    write("Пояснения", "Повторность по CRM-карточкам с минимум двумя завершёнными посещениями до конца периода.")
    write("Пояснения", "Действия из журнала не равны контакту с гостем; статистика по сохранённым данным.")
    return response


@never_cache
@staff_perm_required("operations.view_analytics")
@require_GET
def monthly(request):
    from .monthly_analytics import build_monthly_report, parse_month_period
    context = {"service_choices": SERVICES.items(),
               "filter_from": request.GET.get("month_from", ""),
               "filter_to": request.GET.get("month_to", ""),
               "filter_service": request.GET.get("service", ""),
               "current_month": timezone.localdate().strftime("%Y-%m")}
    try:
        p = parse_month_period(request.GET)
    except ValueError as exc:
        return render(request, "operations/analytics_monthly.html", {**context, "error": str(exc)}, status=400)
    return render(request, "operations/analytics_monthly.html", {**context,
        "filter_from": p.start.strftime("%Y-%m"), "filter_to": p.end.strftime("%Y-%m"),
        "filter_service": p.service, "report": build_monthly_report(p)})


@never_cache
@staff_perm_required("operations.view_analytics")
@require_GET
def monthly_export(request):
    from .monthly_analytics import build_monthly_report, parse_month_period
    try:
        p = parse_month_period(request.GET)
    except ValueError as exc:
        return HttpResponse(str(exc), content_type="text/plain; charset=utf-8", status=400)
    r = build_monthly_report(p)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="muller-monthly-{p.start:%Y-%m}-{p.end:%Y-%m}.csv"'
    response.write("\ufeff")
    writer = csv.writer(response, delimiter=";")
    def write(*cells):
        writer.writerow([safe_cell(cell) for cell in cells])
    write("Müller Hall — помесячная аналитика", p.start.strftime("%Y-%m"), p.end.strftime("%Y-%m"))
    write("Услуга", SERVICES.get(p.service, "Все"))
    write("Месяц визита; если дата не была задана — календарный месяц создания.")
    write("Текущий месяц неполный, может включать будущие бронирования.")
    write("Гости — указанное количество по завершённым записям, не уникальные люди.")
    write("Доля отмен = отменённые бронирования / все бронирования, без визитов без брони.")
    write("Только сохранившиеся заявки и архив очистки; ранее удалённые данные не восстановлены.")
    write("Неявки отмечаются сотрудником; это часть отмен. Старые отмены без вида остаются неизвестными.")
    write()
    fields = ("bookings", "completed", "guests", "cancelled", "cancel_rate", "walkins", "live", "archived")
    headings = ("Брони", "Завершённые визиты", "Гости", "Отменённые брони", "Доля отмен, %", "Завершённые без брони", "В базе", "В архиве")
    write("Месяц", "Неполный месяц", *headings)
    for row in r["months"]:
        write(row["month"].strftime("%Y-%m"), "Да" if row["partial"] else "Нет", *(row[key] for key in fields))
    write("Итого", "", *(r["totals"][key] for key in fields))
    write()
    write("Услуга", *headings)
    for row in r["services"]:
        write(row["name"], *(row[key] for key in fields))
    # Keep the existing monthly CSV row shape; append separate disposition tables.
    reasons = ("no_show", "guest_cancel", "staff_cancel", "unknown_cancel")
    reason_headers = ("Отмеченные неявки", "Отмены по ссылке", "Отмены сотрудником", "Неизвестный вид отмены")
    write()
    write("Месяц — виды отмен", *reason_headers)
    for row in r["months"]:
        write(row["month"].strftime("%Y-%m"), *(row[key] for key in reasons))
    write("Итого", *(r["cancellation_totals"][key] for key in reasons))
    write()
    write("Услуга — виды отмен", *reason_headers)
    for row in r["services"]:
        write(row["name"], *(row[key] for key in reasons))
    return response


@never_cache
@staff_perm_required("operations.view_analytics")
@require_GET
def management(request):
    from .management_analytics import build_management_report, parse_management, GROUPS
    now = timezone.now()
    context = {"service_choices": SERVICES.items(), "group_choices": GROUPS.items(), "today": business_date(now),
               "filter_from":request.GET.get("date_from",""), "filter_to":request.GET.get("date_to",""),
               "filter_service":request.GET.get("service",""), "filter_group":request.GET.get("group","")}
    try:
        p, group = parse_management(request.GET, now)
    except ValueError as exc:
        return render(request,"operations/analytics_management.html",{**context,"error":str(exc)},status=400)
    return render(request,"operations/analytics_management.html",{**context,
        "filter_from":p.start.isoformat(),"filter_to":p.end.isoformat(),"filter_service":p.service,"filter_group":group,
        "report":build_management_report(p,group,now)})


@never_cache
@staff_perm_required("operations.view_analytics")
@require_GET
def management_export(request):
    from .management_analytics import build_management_report, parse_management
    now=timezone.now()
    try:
        p,group=parse_management(request.GET,now)
    except ValueError as exc:
        return HttpResponse(str(exc),content_type="text/plain; charset=utf-8",status=400)
    r=build_management_report(p,group,now)
    response=HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"]=f'attachment; filename="muller-management-{p.start}-{p.end}.csv"'
    response.write("\ufeff")
    writer=csv.writer(response,delimiter=";")
    def write(*cells):
        writer.writerow([safe_cell(cell) for cell in cells])
    write("Müller Hall — управленческий отчёт",p.start,p.end)
    write("Предыдущий равный период",r["previous"].start,r["previous"].end)
    write("Рабочий день","04:00–04:00")
    write("Услуга",SERVICES.get(p.service,"Все"))
    write("Группировка",r["group_label"])
    if r["archive_overlap"]:
        write("Внимание: архив пересекается с месяцами отчёта. Дневные сравнения неполны.")
    if r["current_partial"]:
        write("Текущая рабочая дата не завершена.")
    write("Неявки — явные отметки, часть отмен. Неизвестный вид отмены не считается неявкой.")
    write("Показатель","Текущий","Предыдущий","Разница (для долей — п.п.)","Изменение, % (для количеств)")
    for row in r["comparison"]:
        write(*[row[k] for k in ("label","current","previous","delta","relative")])
    write()
    fields=("bookings","completed","guests","cancelled","no_show","guest_cancel","staff_cancel","unknown_cancel","cancel_rate","no_show_rate","planned","capacity","rate","actual")
    write("Начало","Конец","Брони","Визиты","Гости","Отмены","Неявки","По ссылке","Сотрудником","Неизвестный вид","Отмены, %","Неявки, %","План, ч","Ёмкость, ч","План, %","По отметкам, ч")
    for row in r["trend"]:
        write(row["start"],row["end"],*(row[k] for k in fields))
    write()
    write("Услуга","Брони","Брони прежде","Визиты","Визиты прежде","Отмены","Отмены прежде","Неявки","Неявки прежде")
    for row in r["services"]:
        a,b=row["current"],row["previous"]
        write(row["name"],a["bookings"],b["bookings"],a["completed"],b["completed"],a["cancelled"],b["cancelled"],a["no_show"],b["no_show"])
    write()
    write("Тип ресурса","Активных","Ёмкость, ч","План, ч","План, %","По отметкам, ч")
    for row in r["occupancy"]["resource_groups"]:
        write(*(row[k] for k in ("name","resources","capacity","planned","rate","actual")))
    write("Ресурс","Активен","Тип (текущий)","Ёмкость, ч","План, ч","План, %","По отметкам, ч")
    for row in r["tables"]:
        write(row["name"],"Да" if row["active"] else "Нет",{"table":"Стол","zone":"Зона","unknown":"Неизвестен"}[row["kind"]],
              row["capacity"],row["planned"],row["rate"],row["actual"])
    write("Фактические отметки с",timezone.localtime(r["occupancy"]["tracking_start"]).isoformat() if r["occupancy"]["tracking_start"] else "")
    if r["occupancy"]["actual_partial"]:
        write("Фактическая занятость неполная или отсутствует.")
    write()
    write("Персонал: все услуги, человеко-часы. Открытое время не входит в закрытое; это не расчёт зарплаты.")
    write("Час","План","Закрытые","Открытые отдельно")
    for row in r["staffing"]["hourly"]:
        write(*(row[k] for k in ("label","planned","closed","open")))
    write("Рабочая дата","План","Закрытые","Открытые отдельно")
    for row in r["staffing"]["daily"]:
        write(*(row[k] for k in ("date","planned","closed","open")))
    return response


def forecast_parameters(request):
    horizon = request.GET.get('horizon', '14')
    service = request.GET.get('service', '')
    if horizon not in ('7', '14', '30') or (service and service not in SERVICES):
        raise ValueError('Выберите горизонт 7, 14 или 30 дней и корректную услугу.')
    return int(horizon), service


@never_cache
@staff_perm_required('operations.view_analytics')
@require_GET
def forecast(request):
    from .forecast import build_forecast
    context = {'service_choices': SERVICES.items(), 'horizons': (7,14,30)}
    try:
        horizon, service = forecast_parameters(request)
    except ValueError as exc:
        return render(request, 'operations/analytics_forecast.html', {**context, 'error': str(exc)}, status=400)
    return render(request, 'operations/analytics_forecast.html', {**context, 'horizon': horizon, 'service': service, 'report': build_forecast(horizon, service)})


@never_cache
@staff_perm_required('operations.view_analytics')
@require_GET
def forecast_export(request):
    from .forecast import build_forecast
    try:
        horizon, service = forecast_parameters(request)
    except ValueError as exc:
        return HttpResponse(str(exc), status=400, content_type='text/plain; charset=utf-8')
    report = build_forecast(horizon, service)
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="muller-forecast.csv"'
    response.write('\ufeff')
    writer = csv.writer(response, delimiter=';')
    writer.writerow(['История', report['history_start'], report['history_end'], SERVICES.get(service,'Все')])
    writer.writerow(['Прогноз отключён при архиве или отсутствии завершённых визитов; диапазон — исторический минимум/максимум, не доверительный интервал.'])
    writer.writerow(['Дата','Ожидаемые гости','Мин','Макс','Активные брони','Подтверждённые','Гости по броням','Ёмкость, ч','План, ч','План, %'])
    for row in report['rows']:
        writer.writerow([safe_cell(row[k]) for k in ('date','expected','low','high','booked','confirmed','guests','capacity','planned','rate')])
    return response
