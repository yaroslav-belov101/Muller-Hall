"""Final-release regression tests: historical totals, retention and role navigation."""
import csv
from datetime import date, datetime, time, timedelta, timezone as utc
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.test import TestCase, SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from operations.analytics import build_report, Period
from operations.booking import business_date
from operations.models import ArchivedRequestTotal, ChangeLog, GuestRequest, HallTable, StaffShift, WaitlistEntry
from operations.monthly_analytics import build_monthly_report, parse_month_period
from operations.roles import ADMIN, BARTENDER, CHIEF, WAITER
from operations.tests import PLAIN_STATIC

TODAY = date(2026, 12, 19)
NOW = timezone.make_aware(datetime.combine(TODAY, time(18)))
JAN = date(2026, 1, 1)
FEB = date(2026, 2, 1)
User = get_user_model()


class MonthPeriodTests(SimpleTestCase):
    def test_default_and_bounds(self):
        p = parse_month_period({}, TODAY)
        self.assertEqual((p.start, p.end, p.months), (JAN, date(2026, 12, 1), 12))
        p = parse_month_period({"month_from": "2023-12", "month_to": "2026-11"}, TODAY)
        self.assertEqual(p.months, 36)
        for invalid in (
            {"month_from": "2023-11", "month_to": "2026-11"},
            {"month_from": "2026-02", "month_to": "2026-01"},
            {"month_from": "2026-12", "month_to": "2027-01"},
            {"month_from": "2026-01-01", "month_to": "2026-02"},
            {"month_from": "2026-13", "month_to": "2026-13"},
            {"month_from": "2026-01"}, {"month_to": "2026-02"},
            {"month_from": "1999-12", "month_to": "2000-01"}, {"service": "invalid"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_month_period(invalid, TODAY)


@override_settings(STORAGES=PLAIN_STATIC, STAFF_MFA_REQUIRED=False)
class MonthlyAnalyticsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.chief = User.objects.create_user("chief36", is_staff=True)
        cls.chief.groups.add(Group.objects.get(name=CHIEF))

    def item(self, **fields):
        defaults = dict(name="PRIVATE_NAME_36", phone="+79001112233", reminder_email="private36@example.com",
                        comment="PRIVATE_COMMENT_36", service="table", visit_date=JAN, status="completed", guests=3)
        return GuestRequest.objects.create(**(defaults | fields))

    def period(self, service=""):
        return parse_month_period({"month_from": "2026-01", "month_to": "2026-02", "service": service}, TODAY)

    def test_combines_archive_and_live_without_counting_cancelled_guests(self):
        self.item()
        self.item(status="cancelled", guests=12)
        self.item(is_walkin=True, guests=2)
        self.item(service="bowling", visit_date=FEB)
        self.item(visit_date=date(2026, 3, 1))
        ArchivedRequestTotal.objects.create(month=JAN, service="table", status="completed", requests=4, guests=11)
        ArchivedRequestTotal.objects.create(month=JAN, service="table", status="cancelled", requests=2, guests=99)
        ArchivedRequestTotal.objects.create(month=FEB, service="table", status="completed", is_walkin=True, requests=2, guests=6)
        ArchivedRequestTotal.objects.create(month=FEB, service="table", status="in_progress", is_walkin=True, requests=1, guests=7)
        with self.assertNumQueries(1):
            report = build_monthly_report(self.period("table"), TODAY)
        self.assertEqual(report["totals"], {"records":12,"bookings":8,"completed":8,"guests":22,
                                           "cancelled":3,"walkins":3,"archived":9,"live":3,"cancel_rate":37.5})
        self.assertEqual([row["completed"] for row in report["months"]], [6, 2])
        full = build_monthly_report(self.period(), TODAY)
        self.assertEqual(full["totals"]["completed"], 9)
        self.assertEqual(sum(r["records"] for r in full["services"]), full["totals"]["records"])

    def test_empty_months_are_zero_and_rate_is_undefined(self):
        report = build_monthly_report(self.period(), TODAY)
        self.assertEqual(len(report["months"]), 2)
        self.assertEqual(report["totals"]["bookings"], 0)
        self.assertIsNone(report["totals"]["cancel_rate"])
        self.assertEqual(report["months"][0]["bookings_bar"], 0)
        self.assertFalse(report["includes_current"])

    def test_current_month_includes_future_bookings_and_is_marked_partial(self):
        self.item(visit_date=date(2026, 12, 31), status="confirmed")
        self.item(visit_date=date(2027, 1, 1), status="confirmed")
        p = parse_month_period({"month_from": "2026-12", "month_to": "2026-12"}, TODAY)
        report = build_monthly_report(p, TODAY)
        self.assertEqual(report["totals"]["bookings"], 1)
        self.assertTrue(report["months"][0]["partial"])

    def test_month_fallback_and_purge_preserve_all_totals(self):
        with timezone.override("Europe/Moscow"):
            old = self.item(visit_date=None)
            # 21:30 UTC is already the next calendar month in Moscow.
            GuestRequest.objects.filter(pk=old.pk).update(created_at=datetime(2026, 1, 31, 21, 30, tzinfo=utc.utc))
            scheduled = self.item(visit_date=JAN, guests=2)
            GuestRequest.objects.filter(pk=scheduled.pk).update(created_at=datetime(2026, 2, 1, tzinfo=utc.utc))
            live = self.item(visit_date=FEB, status="confirmed")
            before = build_monthly_report(self.period(), TODAY)
            self.assertEqual([r["completed"] for r in before["months"]], [1, 1])
            with patch("django.utils.timezone.now", return_value=NOW):
                for _ in range(2):
                    call_command("purge_requests", days=30, stdout=StringIO())
            after = build_monthly_report(self.period(), TODAY)
            for key in ("records", "bookings", "completed", "guests", "cancelled", "walkins"):
                self.assertEqual(before["totals"][key], after["totals"][key], key)
            self.assertEqual(after["totals"]["archived"], 2)
            self.assertEqual(after["totals"]["live"], 1)
            self.assertTrue(GuestRequest.objects.filter(pk=live.pk).exists())
            self.assertEqual(set(ArchivedRequestTotal.objects.values_list("month",flat=True)), {JAN,FEB})

    def test_chief_only_and_no_identifiers_in_page_csv(self):
        self.item()
        data = {"month_from":"2026-01", "month_to":"2026-02", "service":"table"}
        for role in (ADMIN, WAITER, BARTENDER):
            user = User.objects.create_user(role, is_staff=True)
            user.groups.add(Group.objects.get(name=role))
            user.user_permissions.add(Permission.objects.get(codename="view_analytics"))
            self.client.force_login(user)
            for route in ("analytics_monthly", "analytics_monthly_export"):
                self.assertEqual(self.client.get(reverse(route), data).status_code,403)
        self.client.force_login(self.chief)
        for route in ("analytics_monthly", "analytics_monthly_export"):
            with patch("django.utils.timezone.now", return_value=NOW):
                res = self.client.get(reverse(route), data)
            self.assertEqual(res.status_code, 200)
            self.assertIn("no-store",res.headers["Cache-Control"])
            for private in ("PRIVATE_NAME_36","+79001112233","PRIVATE_COMMENT_36","private36@example.com"):
                self.assertNotContains(res, private)
        rows = list(csv.reader(StringIO(res.content.decode("utf-8-sig")), delimiter=";"))
        self.assertIn(["2026-01","Нет","1","1","3","0","0.0","0","1","0"],rows)
        self.assertIn("muller-monthly-2026-01-2026-02.csv",res.headers["Content-Disposition"])

    def test_invalid_filters_page_and_export(self):
        self.client.force_login(self.chief)
        for route in ("analytics_monthly", "analytics_monthly_export"):
            self.assertEqual(self.client.get(reverse(route), {"month_from":"2026-01"}).status_code,400)
            self.assertEqual(self.client.post(reverse(route)).status_code,405)

    def test_daily_report_warns_without_adding_monthly_counts(self):
        self.item()
        ArchivedRequestTotal.objects.create(month=JAN, service="table", status="completed", requests=4, guests=11)
        report = build_report(Period(JAN,JAN,"table"),NOW)
        self.assertTrue(report["archive_overlap"])
        self.assertEqual(report["counts"]["completed"],1)
        self.assertEqual(report["counts"]["guests"],3)
        self.assertFalse(build_report(Period(JAN,JAN,"bowling"),NOW)["archive_overlap"])
        self.client.force_login(self.chief)
        with patch("django.utils.timezone.now", return_value=NOW):
            res = self.client.get(reverse("analytics"), {"date_from":str(JAN),"date_to":str(JAN),"service":"table"})
        self.assertContains(res,"Дневная детализация, загрузка и CRM могут быть неполными")

    def test_daily_report_flags_archive_in_previous_month(self):
        ArchivedRequestTotal.objects.create(month=JAN, service="table", status="completed", requests=1, guests=2)
        self.assertTrue(build_report(Period(FEB,FEB),NOW)["archive_overlap"])


class RetentionTests(TestCase):
    def test_keep_recent_visits_and_active_waitlist_scrub_archived_summary(self):
        today = business_date(NOW)
        old_created = NOW - timedelta(days=400)
        request_ids = {}
        for label, visit, status, walkin in (
            ("old",today-timedelta(days=390),"completed",False),
            ("recent",today,"completed",False),
            ("future",today+timedelta(days=5),"cancelled",False),
            ("walkin",today,"in_progress",True),
            ("old-walkin",today-timedelta(days=390),"in_progress",True),
            ("active",today-timedelta(days=390),"confirmed",False),
        ):
            item = GuestRequest.objects.create(service="table", name=label, phone="", visit_date=visit,
                                               status=status, is_walkin=walkin)
            request_ids[label] = item.pk
        GuestRequest.objects.update(created_at=old_created)
        log = ChangeLog.objects.create(request_id=request_ids["old"], action="created", summary="PRIVATE_SUMMARY",
                                        changes={"name":"private"}, ip_address="1.2.3.4")
        def wait(day, status):
            row = WaitlistEntry.objects.create(key=uuid4(), fingerprint="x"*64, service="table", visit_date=day,
                visit_time=time(18), guests=2, duration_minutes=120, consent_at=old_created, status=status)
            WaitlistEntry.objects.filter(pk=row.pk).update(created_at=old_created)
            return row.pk
        future = wait(today+timedelta(days=5),"waiting")
        old = wait(today-timedelta(days=390),"waiting")
        terminal = wait(today,"expired")
        with patch("django.utils.timezone.now", return_value=NOW):
            call_command("purge_requests",days=365,dry_run=True,stdout=StringIO())
            self.assertEqual(GuestRequest.objects.count(),6)
            self.assertEqual(WaitlistEntry.objects.count(),3)
            call_command("purge_requests",days=365,stdout=StringIO())
        self.assertEqual(set(GuestRequest.objects.values_list("name",flat=True)), {"recent","future","walkin","active"})
        self.assertTrue(WaitlistEntry.objects.filter(pk=future).exists())
        self.assertFalse(WaitlistEntry.objects.filter(pk__in=[old,terminal]).exists())
        log.refresh_from_db()
        self.assertIsNone(log.request_id)
        self.assertEqual(log.summary,"История удалённой заявки")
        self.assertEqual(log.changes,{})
        self.assertIsNone(log.ip_address)


@override_settings(STORAGES=PLAIN_STATIC, STAFF_MFA_REQUIRED=False)
class FinalRoleMatrixTests(TestCase):
    def test_all_four_roles_navigation_and_server_permissions(self):
        all_roles = {CHIEF,ADMIN,BARTENDER,WAITER}
        managers = {CHIEF,ADMIN}
        routes = {
            "workspace":all_roles,"staff_overview":managers,"request_list":managers,
            "staff_waitlist":managers,"hall":managers|{WAITER},"staff_menu":all_roles,
            "personal_notices":all_roles,"shift_history":all_roles,"staff_security":all_roles,
            "customer_list":managers,"notifications":managers,
            "analytics":{CHIEF},"analytics_monthly":{CHIEF},"analytics_monthly_export":{CHIEF},
            "analytics_export":{CHIEF},"employees":{CHIEF},"venue_settings":{CHIEF},
            "system_status":{CHIEF},"change_log":{CHIEF},
        }
        for role in all_roles:
            user = User.objects.create_user(role, is_staff=True)
            user.groups.add(Group.objects.get(name=role))
            self.client.force_login(user)
            workspace = self.client.get(reverse("workspace"))
            self.assertContains(workspace, 'class="mobile-sections-toggle"')
            self.assertContains(workspace, 'aria-current="page"')
            self.assertContains(workspace, reverse("shift_history"))
            for route, allowed in routes.items():
                with self.subTest(role=role, route=route):
                    response = self.client.get(reverse(route))
                    if route == "staff_overview" and role not in allowed:
                        self.assertRedirects(response, reverse("hall" if role == WAITER else "staff_menu"), fetch_redirect_response=False)
                    else:
                        self.assertEqual(response.status_code,200 if role in allowed else 403)
                    if role not in allowed:
                        self.assertNotContains(workspace, f'href="{reverse(route)}"')
            self.assertEqual(self.client.post(reverse("workspace"),{"action":"open"}).status_code,302)
            self.assertTrue(StaffShift.objects.filter(employee=user,ended_at__isnull=True).exists())
            self.assertEqual(self.client.post(reverse("workspace"),{"action":"close"}).status_code,302)
            self.assertFalse(StaffShift.objects.filter(employee=user,ended_at__isnull=True).exists())

    def test_anonymous_and_invalid_role_cannot_get_monthly_report(self):
        for route in ("analytics_monthly","analytics_monthly_export"):
            self.assertEqual(self.client.get(reverse(route)).status_code,302)
        user = User.objects.create_user("ambiguous36",is_staff=True)
        user.groups.add(Group.objects.get(name=CHIEF),Group.objects.get(name=WAITER))
        self.client.force_login(user)
        for route in ("analytics_monthly","analytics_monthly_export"):
            self.assertEqual(self.client.get(reverse(route)).status_code,403)

    def test_removed_tables_stay_removed(self):
        self.assertFalse(HallTable.objects.filter(label__in=["63","61","62","65","64"]).exists())
