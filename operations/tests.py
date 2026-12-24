import csv
import gzip
import importlib
import io
import json
import sqlite3
import tempfile
from unittest.mock import patch
from datetime import datetime, timedelta
from pathlib import Path

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .booking import business_date, table_conflicts
from .models import ChangeLog, GuestRequest, HallTable, format_duration
from .views import csv_safe, hall_version, load_menu

User = get_user_model()

# В тестах DEBUG=False, а манифест статики появляется только после collectstatic.
PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


def make_user(username, group=None, **extra):
    user = User.objects.create_user(username, password="pw", is_staff=True, **extra)
    if group:
        user.groups.add(Group.objects.get(name=group))
    return user


def valid_payload(**overrides):
    day = timezone.localdate() + timedelta(days=1)
    if day.weekday() == 0:
        day += timedelta(days=1)
    payload = {
        "service": "bowling", "name": "Иван", "phone": "+7 (900) 000-00-00",
        "date": day.isoformat(), "time": "19:00",
        "people": "4", "duration": "120", "comment": "У окна", "consent": "1",
    }
    payload.update(overrides)
    return payload


class PublicRequestTests(TestCase):
    def setUp(self):
        cache.clear()
        self.url = reverse("create_public_request")

    def post(self, payload):
        return self.client.post(self.url, json.dumps(payload), content_type="application/json")

    def test_creates_request_and_log_with_consent_time(self):
        response = self.post(valid_payload())
        self.assertEqual(response.status_code, 201)
        item = GuestRequest.objects.get()
        self.assertEqual(item.service, "bowling")
        self.assertIsNotNone(item.consent_at)
        self.assertEqual(ChangeLog.objects.filter(request=item, action="created").count(), 1)

    def test_requires_consent(self):
        payload = valid_payload()
        payload.pop("consent")
        self.assertEqual(self.post(payload).status_code, 400)
        self.assertEqual(GuestRequest.objects.count(), 0)

    def test_rejects_bad_phone_past_date_and_huge_party(self):
        self.assertEqual(self.post(valid_payload(phone="abc")).status_code, 400)
        self.assertEqual(self.post(valid_payload(phone="123")).status_code, 400)
        self.assertEqual(self.post(valid_payload(date="2020-01-01")).status_code, 400)
        self.assertEqual(self.post(valid_payload(people="100000")).status_code, 400)
        self.assertEqual(GuestRequest.objects.count(), 0)

    def test_rejects_non_object_json(self):
        self.assertEqual(self.post([1, 2, 3]).status_code, 400)

    def test_honeypot_pretends_success_but_saves_nothing(self):
        response = self.post(valid_payload(hp_field="http://spam"))
        self.assertEqual(response.status_code, 201)
        self.assertEqual(GuestRequest.objects.count(), 0)

    @override_settings(PUBLIC_REQUEST_LIMIT=2)
    def test_rate_limit(self):
        self.assertEqual(self.post(valid_payload()).status_code, 201)
        self.assertEqual(self.post(valid_payload()).status_code, 201)
        self.assertEqual(self.post(valid_payload()).status_code, 429)
        self.assertEqual(GuestRequest.objects.count(), 2)

    @override_settings(REQUEST_NOTIFICATION_EMAIL="manager@example.com", DEFAULT_FROM_EMAIL="site@example.com")
    @patch("operations.request_common.send_mail", return_value=1)
    def test_new_request_sends_staff_notification(self, send_mail_mock):
        response = self.post(valid_payload())
        self.assertEqual(response.status_code, 201)
        item = GuestRequest.objects.get()
        send_mail_mock.assert_called_once()
        args, kwargs = send_mail_mock.call_args
        self.assertIn(f"#{item.pk}", args[0])
        self.assertEqual(args[2], "site@example.com")
        self.assertEqual(args[3], ["manager@example.com"])

    @override_settings(REQUEST_NOTIFICATION_EMAIL="")
    @patch("operations.request_common.send_mail")
    def test_email_notification_is_optional(self, send_mail_mock):
        response = self.post(valid_payload())
        self.assertEqual(response.status_code, 201)
        send_mail_mock.assert_not_called()

    def test_guest_cannot_set_staff_fields(self):
        self.post(valid_payload(staff_note="hack", status="completed"))
        item = GuestRequest.objects.get()
        self.assertEqual(item.staff_note, "")
        self.assertEqual(item.status, "new")

    @override_settings(PUBLIC_REQUEST_LIMIT=1000)
    def test_service_must_be_a_known_code_not_a_russian_label(self):
        for bad in ("Боулинг", "other", "", None, "BOWLING"):
            self.assertEqual(self.post(valid_payload(service=bad)).status_code, 400, bad)
        self.assertEqual(GuestRequest.objects.count(), 0)
        for good in ("table", "bowling", "billiards", "banquet"):
            self.assertEqual(self.post(valid_payload(service=good, guests="30")).status_code, 201, good)

    @override_settings(PUBLIC_REQUEST_LIMIT=1000)
    def test_duration_is_stored_in_minutes_and_validated(self):
        self.assertEqual(self.post(valid_payload(duration="180")).status_code, 201)
        self.assertEqual(GuestRequest.objects.get().duration_minutes, 180)
        for bad in ("2 часа", "-5", "45", "99999"):
            self.assertEqual(self.post(valid_payload(duration=bad)).status_code, 400, bad)
        self.assertEqual(self.post(valid_payload(service="table", duration="")).status_code, 201)
        self.assertIsNone(GuestRequest.objects.order_by("-pk").first().duration_minutes)


@override_settings(STORAGES=PLAIN_STATIC)
class StaffTests(TestCase):
    def setUp(self):
        self.staff = make_user("admin", "Главный администратор")
        self.other = make_user("manager", "Администратор")
        self.item = GuestRequest.objects.create(
            service="table", name="=cmd|' /C calc'!A0", phone="+79000000000", assigned_to=self.other)

    def test_csv_export_escapes_formulas_and_keeps_phone(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("export_requests"))
        rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig")), delimiter=";"))
        self.assertTrue(rows[1][2].startswith("'="))
        self.assertEqual(rows[1][3], "'+79000000000")
        self.assertEqual(csv_safe("-5+3"), "'-5+3")
        self.assertEqual(csv_safe("@SUM(1)"), "'@SUM(1)")

    def test_status_update_without_assignee_keeps_assignee(self):
        self.client.force_login(self.staff)
        self.client.post(reverse("update_request_status", args=[self.item.pk]), {"status": "confirmed"})
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, "confirmed")
        self.assertEqual(self.item.assigned_to, self.other)

    def test_status_update_does_not_redirect_to_foreign_host(self):
        self.client.force_login(self.staff)
        response = self.client.post(
            reverse("update_request_status", args=[self.item.pk]), {"status": "confirmed"},
            HTTP_REFERER="https://evil.example/")
        self.assertEqual(response.url, reverse("request_list"))

    def test_panel_requires_staff(self):
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 302)
        User.objects.create_user("guest", password="pw")
        self.client.login(username="guest", password="pw")
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 403)

    def test_detail_page_renders_date_inputs_in_iso(self):
        self.item.visit_date = timezone.localdate()
        self.item.save()
        self.client.force_login(self.staff)
        html = self.client.get(reverse("request_detail", args=[self.item.pk])).content.decode()
        self.assertIn(f'value="{self.item.visit_date.isoformat()}"', html)


@override_settings(STORAGES=PLAIN_STATIC)
class PublicPagesTests(TestCase):
    def test_pages_render(self):
        for name in ("home", "privacy", "menu", "sitemap", "robots"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)

    def test_sitemap_contains_only_public_pages(self):
        response = self.client.get(reverse("sitemap"))
        body = response.content.decode()
        self.assertIn(reverse("home"), body)
        self.assertIn(reverse("menu"), body)
        self.assertNotIn("/staff/", body)

    def test_robots_blocks_private_routes_and_points_to_sitemap(self):
        body = self.client.get(reverse("robots")).content.decode()
        self.assertIn("Disallow: /staff/", body)
        self.assertIn("Disallow: /api/", body)
        self.assertIn("/sitemap.xml", body)

    def test_menu_data_is_sane(self):
        menus = load_menu()["menus"]
        self.assertEqual([m["id"] for m in menus], ["main", "lunch", "kids"])
        for menu in menus:
            for section in menu["sections"]:
                self.assertTrue(section["items"], section["title"])
                for item in section["items"]:
                    self.assertTrue(item["name"])
                    self.assertTrue(item["price"] is None or item["price"] > 0, item["name"])
        html = self.client.get(reverse("menu")).content.decode()
        self.assertIn("Паста «Грин»", html)
        self.assertIn("VEGAN", html)


@override_settings(STORAGES=PLAIN_STATIC)
class RolesTests(TestCase):
    def setUp(self):
        self.item = GuestRequest.objects.create(service="table", name="Анна", phone="+79000000000")

    def test_default_roles_exist(self):
        self.assertEqual(set(Group.objects.values_list("name", flat=True)), {"Главный администратор", "Администратор", "Бармен", "Официант"})
        self.assertTrue(Group.objects.get(name="Администратор").permissions.filter(codename="view_halltable").exists())

    def test_staff_without_group_has_no_access(self):
        self.client.force_login(make_user("nogroup"))
        for name in ("dashboard", "request_list", "change_log"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403, name)

    def test_viewer_is_read_only(self):
        self.client.force_login(make_user("viewer", "Официант"))
        self.assertEqual(self.client.get(reverse("request_list")).status_code, 403)
        detail = self.client.get(reverse("request_detail", args=[self.item.pk]))
        self.assertEqual(detail.status_code, 403)
        self.assertEqual(self.client.post(reverse("request_detail", args=[self.item.pk]), {"name": "X"}).status_code, 403)
        self.assertEqual(self.client.post(reverse("update_request_status", args=[self.item.pk]), {"status": "confirmed"}).status_code, 403)
        self.assertEqual(self.client.post(reverse("take_request", args=[self.item.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("export_requests")).status_code, 403)
        self.assertEqual(self.client.get(reverse("change_log")).status_code, 403)

    def test_operator_can_edit_but_not_export_or_see_log(self):
        self.client.force_login(make_user("op", "Администратор"))
        self.client.post(reverse("update_request_status", args=[self.item.pk]), {"status": "confirmed"})
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, "confirmed")
        self.assertEqual(self.client.get(reverse("export_requests")).status_code, 403)
        self.assertEqual(self.client.get(reverse("change_log")).status_code, 403)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)

    def test_administrator_can_export_and_see_log(self):
        self.client.force_login(make_user("boss", "Главный администратор"))
        self.assertEqual(self.client.get(reverse("export_requests")).status_code, 200)
        self.assertEqual(self.client.get(reverse("change_log")).status_code, 200)

    def test_take_request_assigns_user_and_starts_work(self):
        user = make_user("op", "Администратор")
        self.client.force_login(user)
        self.client.post(reverse("take_request", args=[self.item.pk]))
        self.item.refresh_from_db()
        self.assertEqual(self.item.assigned_to, user)
        self.assertEqual(self.item.status, "in_progress")
        self.assertTrue(ChangeLog.objects.filter(request=self.item).exists())

    def test_assignee_choices_are_active_staff_only(self):
        make_user("op", "Администратор")
        User.objects.create_user("visitor", password="pw")
        self.client.force_login(make_user("boss", "Главный администратор"))
        html = self.client.get(reverse("request_detail", args=[self.item.pk])).content.decode()
        self.assertIn(">op<", html)
        self.assertNotIn(">visitor<", html)


@override_settings(STORAGES=PLAIN_STATIC)
class ListTests(TestCase):
    def setUp(self):
        self.client.force_login(make_user("boss", "Главный администратор"))
        today = business_date()
        GuestRequest.objects.create(service="table", name="Сегодня", phone="+79000000001", visit_date=today)
        GuestRequest.objects.create(service="banquet", name="Банкет", phone="+79000000002", visit_date=today + timedelta(days=30))
        GuestRequest.objects.create(service="table", name="Отмена", phone="+79000000003", visit_date=today, status="cancelled")

    def names(self, query):
        response = self.client.get(reverse("request_list") + query)
        return {item.name for item in response.context["page"]}

    def test_presets(self):
        self.assertEqual(self.names("?preset=today"), {"Сегодня"})
        self.assertEqual(self.names("?preset=banquets"), {"Банкет"})
        self.assertEqual(self.names("?preset=new"), {"Сегодня", "Банкет", })
        self.assertEqual(self.names("?preset=unassigned"), {"Сегодня", "Банкет"})

    def test_pagination(self):
        for i in range(30):
            GuestRequest.objects.create(service="table", name=f"G{i}", phone="+79000000009")
        response = self.client.get(reverse("request_list"))
        self.assertEqual(len(response.context["page"]), 25)
        self.assertEqual(response.context["total"], 33)
        self.assertEqual(len(self.client.get(reverse("request_list") + "?page=2").context["page"]), 8)

    def test_export_respects_preset(self):
        response = self.client.get(reverse("export_requests") + "?preset=banquets")
        rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig")), delimiter=";"))
        self.assertEqual(len(rows), 2)

    def test_dashboard_renders(self):
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)


@override_settings(STORAGES=PLAIN_STATIC, LOGIN_FAIL_LIMIT=3)
class LoginThrottleTests(TestCase):
    def setUp(self):
        cache.clear()
        make_user("boss", "Главный администратор")

    def attempt(self, password):
        return self.client.post(reverse("login"), {"username": "boss", "password": password})

    def test_lockout_after_failures_even_with_correct_password(self):
        for _ in range(3):
            self.assertEqual(self.attempt("wrong").status_code, 200)
        locked = self.attempt("pw")
        self.assertEqual(locked.status_code, 429)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_successful_login_resets_user_counter(self):
        self.attempt("wrong")
        self.assertEqual(self.attempt("pw").status_code, 302)

    def test_admin_login_is_throttled_too(self):
        for _ in range(3):
            self.client.post("/django-admin/login/", {"username": "boss", "password": "wrong"})
        self.assertEqual(self.client.post("/django-admin/login/", {"username": "boss", "password": "pw"}).status_code, 429)


@override_settings(STORAGES=PLAIN_STATIC)
class PrivacyAndPurgeTests(TestCase):
    def test_privacy_shows_draft_note_until_configured(self):
        self.assertContains(self.client.get(reverse("privacy")), "Шаблон.")
        with override_settings(OPERATOR_NAME="ООО Тест", OPERATOR_ADDRESS="г. Йошкар-Ола", OPERATOR_EMAIL="a@b.ru", PRIVACY_RETENTION="1 год"):
            html = self.client.get(reverse("privacy")).content.decode()
        self.assertIn("ООО Тест", html)
        self.assertIn("1 год", html)
        self.assertNotIn("Шаблон.", html)

    def test_purge_removes_old_closed_requests_and_scrubs_log(self):
        old = GuestRequest.objects.create(service="table", name="Старая", phone="+79000000001", status="completed")
        GuestRequest.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=400))
        fresh = GuestRequest.objects.create(service="table", name="Свежая", phone="+79000000002", status="completed")
        active = GuestRequest.objects.create(service="table", name="Старая активная", phone="+79000000003")
        GuestRequest.objects.filter(pk=active.pk).update(created_at=timezone.now() - timedelta(days=400))
        entry = ChangeLog.objects.create(request=old, action="created", summary="x", changes={"Гость": {"было": "—", "стало": "Старая"}}, ip_address="1.2.3.4")
        call_command("purge_requests", "--days", "365", stdout=io.StringIO())
        self.assertEqual(set(GuestRequest.objects.values_list("name", flat=True)), {"Свежая", "Старая активная"})
        entry.refresh_from_db()
        self.assertEqual(entry.changes, {})
        self.assertIsNone(entry.ip_address)


@override_settings(STORAGES=PLAIN_STATIC)
class HallTests(TestCase):
    def setUp(self):
        self.admin = make_user("boss", "Главный администратор")
        self.table = HallTable.objects.get(label="40")
        self.day = timezone.localdate() + timedelta(days=1)

    def save(self, rows, deleted=(), version=None):
        version = hall_version(HallTable.objects.all()) if version is None else version
        return self.client.post(reverse("hall_save"), json.dumps({"tables": rows, "deleted": list(deleted), "version": version}),
                                content_type="application/json")

    def row(self, table, **overrides):
        data = {"id": table.pk, "label": table.label, "kind": table.kind, "shape": table.shape, "x": table.x,
                "y": table.y, "w": table.w, "h": table.h, "seats": table.seats, "note": table.note, "is_active": True}
        data.update(overrides)
        return data

    def test_plan_is_seeded_from_sketch(self):
        labels = set(HallTable.objects.values_list("label", flat=True))
        self.assertFalse(labels & {"61", "62", "63", "64", "65"})
        self.assertTrue({str(n) for n in range(40, 63)} - {"57", "58", "59", "61", "62", "60"} <= labels)
        self.assertTrue({"Бар", "VIP", "Банкет", "Д/К", "Шар 1", "Шар 4", "60"} <= labels)
        self.assertEqual(HallTable.objects.count(), 26)
        for t in HallTable.objects.all():
            self.assertLessEqual(t.x + t.w, HallTable.PLAN_WIDTH, t.label)
            self.assertLessEqual(t.y + t.h, HallTable.PLAN_HEIGHT, t.label)

    def test_view_roles_see_page_but_only_admin_edits(self):
        for group, edits in (("Администратор", False), ("Официант", False), ("Главный администратор", True)):
            self.client.force_login(make_user(f"u-{group}", group))
            response = self.client.get(reverse("hall"))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.context["hall_data"]["canEdit"], edits)
            status = self.save([self.row(self.table, x=100)]).status_code
            self.assertEqual(status, 200 if edits else 403)
        self.client.logout()
        self.client.force_login(make_user("nogroup"))
        self.assertEqual(self.client.get(reverse("hall")).status_code, 403)

    def test_save_updates_creates_and_logs(self):
        self.client.force_login(self.admin)
        new = {"id": None, "label": "70", "kind": "table", "shape": "diamond", "x": 10, "y": 10, "w": 60, "h": 60,
               "seats": 4, "note": "", "is_active": True}
        response = self.save([self.row(self.table, seats=6, x=200), new])
        self.assertEqual(response.json(), {"ok": True, "created": 1, "changed": 1, "removed": 0})
        self.table.refresh_from_db()
        self.assertEqual((self.table.seats, self.table.x), (6, 200))
        self.assertTrue(HallTable.objects.filter(label="70", shape="diamond").exists())
        self.assertTrue(ChangeLog.objects.filter(summary__startswith="Изменена схема зала").exists())

    def test_save_rejects_bad_data_atomically(self):
        self.client.force_login(self.admin)
        bad_bounds = self.row(HallTable.objects.get(label="41"), x=990)
        for bad in (bad_bounds, self.row(self.table, label=""), self.row(self.table, label="41"), self.row(self.table, kind="hack"),
                    self.row(self.table, w=5), self.row(self.table, seats=0)):
            response = self.save([self.row(self.table, seats=9), bad])
            self.assertEqual(response.status_code, 400, bad)
        self.table.refresh_from_db()
        self.assertIsNone(self.table.seats)  # первая правка откатилась вместе с ошибочной
        self.assertEqual(self.client.post(reverse("hall_save"), "[]", content_type="application/json").status_code, 400)

    def test_cannot_delete_table_with_active_requests_but_can_hide(self):
        GuestRequest.objects.create(service="table", name="Гость", phone="+79000000000", table=self.table, visit_date=self.day)
        self.client.force_login(self.admin)
        self.assertEqual(self.save([], deleted=[self.table.pk]).status_code, 400)
        self.assertTrue(HallTable.objects.filter(pk=self.table.pk).exists())
        self.assertEqual(self.save([self.row(self.table, is_active=False)]).status_code, 200)
        spare = HallTable.objects.get(label="46")
        self.assertEqual(self.save([], deleted=[spare.pk]).json()["removed"], 1)

    def test_assign_unassign_and_conflict_warning(self):
        op = make_user("op", "Администратор")
        self.client.force_login(op)
        first = GuestRequest.objects.create(service="table", name="Первый", phone="+79000000001", visit_date=self.day, visit_time="18:00")
        second = GuestRequest.objects.create(service="table", name="Второй", phone="+79000000002", visit_date=self.day, visit_time="19:00")
        self.client.post(reverse("set_request_table", args=[first.pk]), {"table": self.table.pk})
        response = self.client.post(reverse("set_request_table", args=[second.pk]), {"table": self.table.pk}, follow=True)
        texts = [str(m) for m in response.context["messages"]]
        self.assertTrue(any("18:00" in t and "уже есть" in t for t in texts), texts)
        first.refresh_from_db()
        self.assertEqual(first.table, self.table)
        self.client.post(reverse("set_request_table", args=[first.pk]), {"table": ""})
        first.refresh_from_db()
        self.assertIsNone(first.table)
        self.assertTrue(ChangeLog.objects.filter(request=first, summary__contains="изменён стол").exists())

    def test_cannot_assign_bar_hidden_or_unknown_table(self):
        self.client.force_login(make_user("op", "Администратор"))
        item = GuestRequest.objects.create(service="table", name="Г", phone="+79000000001")
        hidden = HallTable.objects.get(label="46")
        hidden.is_active = False
        hidden.save()
        for pk in (HallTable.objects.get(label="Бар").pk, hidden.pk, 99999, "abc"):
            self.client.post(reverse("set_request_table", args=[item.pk]), {"table": pk})
            item.refresh_from_db()
            self.assertIsNone(item.table, pk)

    def test_viewer_cannot_assign(self):
        self.client.force_login(make_user("viewer", "Официант"))
        item = GuestRequest.objects.create(service="table", name="Г", phone="+79000000001")
        self.assertEqual(self.client.post(reverse("set_request_table", args=[item.pk]), {"table": self.table.pk}).status_code, 403)

    def test_hall_page_data_for_date(self):
        self.client.force_login(self.admin)
        booked = GuestRequest.objects.create(service="table", name="За столом", phone="+79000000001", table=self.table, visit_date=self.day, visit_time="18:00")
        GuestRequest.objects.create(service="table", name="Без стола", phone="+79000000002", visit_date=self.day)
        GuestRequest.objects.create(service="bowling", name="Боулинг", phone="+79000000003", visit_date=self.day)
        GuestRequest.objects.create(service="table", name="Отмена", phone="+79000000004", table=self.table, visit_date=self.day, status="cancelled")
        data = self.client.get(reverse("hall") + f"?date={self.day.isoformat()}").context["hall_data"]
        self.assertEqual([b["id"] for b in data["bookings"][self.table.pk]], [booked.pk])
        self.assertEqual([b["name"] for b in data["unassigned"]], ["Без стола"])

    def test_request_form_offers_only_bookable_active_tables(self):
        self.client.force_login(self.admin)
        item = GuestRequest.objects.create(service="table", name="Г", phone="+79000000001")
        html = self.client.get(reverse("request_detail", args=[item.pk])).content.decode()
        self.assertIn(">VIP<", html)
        self.assertNotIn(">Бар<", html)
        self.assertNotIn(">Р/к<", html)


class DurationFormatTests(TestCase):
    def test_labels(self):
        self.assertEqual(
            [format_duration(m) for m in (30, 60, 90, 120, 240, 300, 480)],
            ["30 мин", "1 час", "1 ч 30 мин", "2 часа", "4 часа", "5 часов", "8 часов"])
        self.assertEqual(format_duration(None), "")

    def test_migration_parses_old_free_text(self):
        parse = importlib.import_module("operations.migrations.0012_duration_minutes_walkin_indexes").parse_minutes
        self.assertEqual([parse(t) for t in ("1 час", "2 часа", "1,5 часа", "4 часа")], [60, 120, 90, 240])
        self.assertEqual([parse(t) for t in ("", "много", "15 часов", None)], [None, None, None, None])


class TableConflictTests(TestCase):
    def setUp(self):
        self.table = HallTable.objects.get(label="40")
        self.other_table = HallTable.objects.get(label="41")
        self.day = timezone.localdate() + timedelta(days=2)

    def make(self, time=None, minutes=None, **extra):
        defaults = dict(service="table", name=f"Г{time}", phone="+79000000000", visit_date=self.day,
                        visit_time=time, duration_minutes=minutes, table=self.table)
        defaults.update(extra)
        return GuestRequest.objects.get(pk=GuestRequest.objects.create(**defaults).pk)  # заново из БД: время становится time

    def names(self, item):
        return [c.request.name for c in table_conflicts(item)]

    def scenario(self, existing, probe, day_offset):
        day = self.day + timedelta(days=day_offset)
        for time, minutes in existing:
            self.make(time, minutes, visit_date=day)
        return self.names(self.make(*probe, visit_date=day))

    def test_overlap_uses_duration_and_default_two_hours(self):
        self.assertEqual(self.scenario([("18:00", None)], ("19:00", None), 0), ["Г18:00"])   # 18–20 по умолчанию
        self.assertEqual(self.scenario([("18:00", None)], ("20:00", None), 1), [])           # встык — не пересечение
        self.assertEqual(self.scenario([("17:00", 60)], ("18:00", None), 2), [])             # 17–18 и 18–20
        self.assertEqual(self.scenario([("17:00", 60)], ("16:30", 90), 3), ["Г17:00"])       # 16:30–18:00 задевает 17–18

    def test_other_table_cancelled_and_completed_are_ignored(self):
        item = self.make("18:00")
        self.make("18:30", table=self.other_table)
        self.make("18:30", status="cancelled")
        self.make("18:30", status="completed")
        self.assertEqual(table_conflicts(item), [])

    def test_extra_tables_count(self):
        joined = self.make("18:00")
        joined.extra_tables.add(self.other_table)
        probe = self.make("19:00", table=self.other_table)
        self.assertEqual(self.names(probe), ["Г18:00"])

    def test_booking_past_midnight_and_night_times(self):
        late = self.make("23:00", 180)                  # до 02:00 следующих суток
        night = self.make("01:00", 60)                  # 01:00 относится к ночи этого же дня
        self.assertEqual(self.names(night), ["Г23:00"])
        self.assertEqual(self.names(late), ["Г01:00"])

    def test_missing_time_is_reported_as_unknown(self):
        known = self.make("18:00")
        vague = self.make(None)
        self.assertEqual([(c.request.pk, c.unknown_time) for c in table_conflicts(vague)], [(known.pk, True)])
        self.assertEqual([(c.request.pk, c.unknown_time) for c in table_conflicts(known)], [(vague.pk, True)])

    @override_settings(STORAGES=PLAIN_STATIC)
    def test_staff_gets_warning_only_for_real_overlap(self):
        self.client.force_login(make_user("op", "Администратор"))
        a = self.make("18:00", table=None)
        b = self.make("19:00", table=None)
        c = self.make("21:00", table=None)
        self.client.post(reverse("set_request_table", args=[a.pk]), {"table": self.table.pk})
        overlap = self.client.post(reverse("set_request_table", args=[b.pk]), {"table": self.table.pk}, follow=True)
        clear = self.client.post(reverse("set_request_table", args=[c.pk]), {"table": self.table.pk}, follow=True)
        self.assertTrue(any("пересекающиеся" in str(m) and "18:00" in str(m) for m in overlap.context["messages"]))
        self.assertFalse(any("пересекающиеся" in str(m) for m in clear.context["messages"]))

    @override_settings(STORAGES=PLAIN_STATIC)
    def test_detail_page_lists_conflicts_and_duration_select(self):
        self.client.force_login(make_user("boss", "Главный администратор"))
        self.make("18:00")
        item = self.make("19:00")
        response = self.client.get(reverse("request_detail", args=[item.pk]))
        self.assertEqual(len(response.context["conflicts"]), 1)
        self.assertContains(response, "Пересечение по столу")
        self.assertContains(response, 'name="duration_minutes"')
        self.assertContains(response, "1 ч 30 мин")


@override_settings(STORAGES=PLAIN_STATIC)
class WalkinTests(TestCase):
    def setUp(self):
        self.client.force_login(make_user("boss", "Главный администратор"))
        self.table = HallTable.objects.get(label="40")

    def seat(self, guests="3", table=None):
        return self.client.post(reverse("hall_seat"), {"action": "walkin", "table": (table or self.table).pk, "guests": guests})

    def test_walkin_is_flagged_and_has_no_fake_phone(self):
        self.seat()
        item = GuestRequest.objects.get()
        self.assertTrue(item.is_walkin)
        self.assertEqual(item.phone, "")
        self.assertEqual(item.shift_state, "seated")

    def test_walkin_is_excluded_from_lists_counts_csv_and_polling(self):
        real = GuestRequest.objects.create(service="table", name="Анна", phone="+79000000001", visit_date=business_date())
        self.seat()
        listing = self.client.get(reverse("request_list"))
        self.assertEqual([i.pk for i in listing.context["page"]], [real.pk])
        self.assertEqual(self.client.get(reverse("staff_overview")).context["today_count"], 1)
        rows = list(csv.reader(io.StringIO(self.client.get(reverse("export_requests")).content.decode("utf-8-sig")), delimiter=";"))
        self.assertEqual(len(rows), 2)
        self.assertEqual(self.client.get(reverse("new_count")).json(), {"new": 1, "notices": 0})

    def test_walkin_is_visible_on_hall_and_editable_without_phone(self):
        self.seat()
        item = GuestRequest.objects.get()
        hall = self.client.get(reverse("hall")).context["hall_data"]
        self.assertEqual([b["walkin"] for b in hall["bookings"][self.table.pk]], [True])
        page = self.client.get(reverse("request_detail", args=[item.pk]))
        self.assertContains(page, "Без брони")
        response = self.client.post(reverse("request_detail", args=[item.pk]), {
            "version": page.context["version"], "service": "table", "name": "Гость без брони", "phone": "",
            "guests": "5", "visit_date": item.visit_date.isoformat()})
        self.assertEqual(response.status_code, 302)
        item.refresh_from_db()
        self.assertEqual(item.guests, 5)

    def test_cannot_seat_on_busy_table(self):
        self.seat()
        self.seat()
        self.assertEqual(GuestRequest.objects.count(), 1)

    def at(self, year, month, day, hour, minute):
        from datetime import datetime
        from unittest import mock
        return mock.patch("django.utils.timezone.now", return_value=timezone.make_aware(datetime(year, month, day, hour, minute)))

    def test_walkin_warns_about_upcoming_booking(self):
        with self.at(2026, 12, 18, 20, 0):                       # пятница, 20:00
            GuestRequest.objects.create(service="table", name="Скоро", phone="+79000000002", table=self.table,
                                        visit_date=business_date(), visit_time="20:30")
            response = self.client.post(reverse("hall_seat"), {"action": "walkin", "table": self.table.pk, "guests": "2"}, follow=True)
        self.assertTrue(any("пересекающиеся" in str(m) and "20:30" in str(m) for m in response.context["messages"]))

    def test_walkin_after_midnight_belongs_to_the_evening_and_stays_on_the_hall(self):
        with self.at(2026, 12, 19, 1, 30):                       # суббота, 01:30: ещё пятничный вечер
            self.seat()
            item = GuestRequest.objects.get()
            hall = self.client.get(reverse("hall")).context["hall_data"]
        self.assertEqual(item.visit_date.isoformat(), "2026-12-18")
        self.assertEqual(hall["date"], "2026-12-18")
        self.assertTrue(hall["isToday"])
        self.assertEqual([b["id"] for b in hall["bookings"][self.table.pk]], [item.pk])

    def test_business_date_boundaries(self):
        for (d, h, m), expected in {(19, 1, 30): "2026-12-18", (19, 3, 59): "2026-12-18",
                                    (19, 4, 0): "2026-12-19", (18, 23, 59): "2026-12-18"}.items():
            with self.at(2026, 12, d, h, m):
                self.assertEqual(business_date().isoformat(), expected, (d, h, m))

    def test_purge_removes_old_walkins_in_any_status(self):
        self.seat()
        GuestRequest.objects.update(created_at=timezone.now() - timedelta(days=400),
                                    visit_date=business_date()-timedelta(days=400))
        call_command("purge_requests", "--days", "365", stdout=io.StringIO())
        self.assertEqual(GuestRequest.objects.count(), 0)


@override_settings(STORAGES=PLAIN_STATIC)
class EditConflictTests(TestCase):
    def setUp(self):
        self.a = make_user("anna", "Администратор")
        self.b = make_user("boris", "Администратор")
        self.item = GuestRequest.objects.create(service="table", name="Гость", phone="+79000000000", guests=2)
        self.url = reverse("request_detail", args=[self.item.pk])

    def payload(self, version, **extra):
        data = {"version": version, "service": "table", "name": "Гость", "phone": "+79000000000", "guests": "2"}
        data.update(extra)
        return data

    def open_version(self, user):
        self.client.force_login(user)
        return self.client.get(self.url).context["version"]

    def test_second_editor_does_not_overwrite_and_sees_their_input(self):
        version = self.open_version(self.a)                    # оба открыли карточку
        self.client.logout()
        self.assertEqual(self.open_version(self.b), version)
        self.client.logout()
        self.client.force_login(self.a)
        self.assertEqual(self.client.post(self.url, self.payload(version, guests="4")).status_code, 302)
        self.client.logout()
        self.client.force_login(self.b)
        response = self.client.post(self.url, self.payload(version, guests="9", staff_note="от Бориса"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Заявку только что изменили")
        self.assertContains(response, "anna")
        self.assertContains(response, "от Бориса")             # правки Бориса остались в форме
        self.item.refresh_from_db()
        self.assertEqual((self.item.guests, self.item.staff_note), (4, ""))
        # с новой версией Борис сохраняет осознанно
        retry = self.client.post(self.url, self.payload(response.context["version"], guests="9"))
        self.assertEqual(retry.status_code, 302)
        self.item.refresh_from_db()
        self.assertEqual(self.item.guests, 9)

    def test_status_change_from_another_screen_also_invalidates_version(self):
        version = self.open_version(self.a)
        self.client.post(reverse("update_request_status", args=[self.item.pk]), {"status": "confirmed"})
        response = self.client.post(self.url, self.payload(version, guests="7"))
        self.assertEqual(response.status_code, 200)
        self.item.refresh_from_db()
        self.assertEqual((self.item.guests, self.item.status), (2, "confirmed"))

    def test_missing_version_is_rejected(self):
        self.client.force_login(self.a)
        data = self.payload("")
        data.pop("version")
        self.assertEqual(self.client.post(self.url, data).status_code, 200)
        self.item.refresh_from_db()
        self.assertEqual(self.item.guests, 2)

    def test_status_update_keeps_other_fields(self):
        self.client.force_login(self.a)
        GuestRequest.objects.filter(pk=self.item.pk).update(guests=11)   # «чужая» правка после загрузки
        self.client.post(reverse("take_request", args=[self.item.pk]))
        self.item.refresh_from_db()
        self.assertEqual(self.item.guests, 11)


@override_settings(STORAGES=PLAIN_STATIC, LOGIN_FAIL_LIMIT=3)
class LoginPairThrottleTests(TestCase):
    ATTACKER = {"REMOTE_ADDR": "10.9.9.9"}

    def setUp(self):
        cache.clear()
        make_user("boss", "Главный администратор")

    def login(self, user, password, **extra):
        return self.client.post(reverse("login"), {"username": user, "password": password}, **extra)

    def test_stranger_cannot_lock_the_real_user_out(self):
        for _ in range(3):
            self.login("boss", "wrong", **self.ATTACKER)
        self.assertEqual(self.login("boss", "pw", **self.ATTACKER).status_code, 429)   # атакующий заблокирован
        self.assertEqual(self.login("boss", "pw").status_code, 302)                    # сотрудник входит со своего адреса

    def test_success_resets_only_that_pair(self):
        self.login("boss", "wrong")
        self.login("boss", "wrong")
        self.assertEqual(self.login("boss", "pw").status_code, 302)
        self.client.logout()
        for _ in range(2):
            self.login("boss", "wrong")
        self.assertEqual(self.login("boss", "pw").status_code, 302)    # счётчик пары начался заново

    @override_settings(LOGIN_FAIL_IP_LIMIT=4)
    def test_password_spraying_from_one_ip_is_blocked_whole(self):
        for name in ("u1", "u2", "u3", "u4"):
            self.login(name, "x", **self.ATTACKER)
        self.assertEqual(self.login("boss", "pw", **self.ATTACKER).status_code, 429)
        self.assertEqual(self.login("boss", "pw").status_code, 302)

    def test_message_shows_configured_minutes(self):
        for _ in range(3):
            self.login("boss", "wrong")
        self.assertContains(self.login("boss", "pw"), "15 мин", status_code=429)


class BackupCommandTests(TestCase):
    def make_db(self, path):
        con = sqlite3.connect(path)
        con.execute("create table t (v text)")
        con.execute("insert into t values ('привет')")
        con.commit()
        con.close()

    def test_backup_is_consistent_compressed_and_rotated(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp) / "db.sqlite3", Path(tmp) / "backups"
            self.make_db(source)
            for _ in range(4):
                call_command("backup_db", "--source", str(source), "--dir", str(target), "--keep", "2", stdout=io.StringIO())
            copies = sorted(target.glob("muller-*.sqlite3.gz"))
            self.assertEqual(len(copies), 2)
            self.assertEqual(list(target.glob("*.part")) + list(target.glob("*.sqlite3")), [])   # временных файлов не остаётся
            restored = Path(tmp) / "restored.sqlite3"
            restored.write_bytes(gzip.decompress(copies[-1].read_bytes()))
            con = sqlite3.connect(restored)
            self.assertEqual(con.execute("select v from t").fetchall(), [("привет",)])
            con.close()

    def test_missing_source_is_an_error(self):
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            call_command("backup_db", "--source", "/nonexistent/db.sqlite3", stdout=io.StringIO())


class IndexTests(TestCase):
    def test_indexes_are_declared(self):
        names = {i.name for i in GuestRequest._meta.indexes}
        self.assertEqual(names, {"req_visit_status_idx", "req_status_created_idx", "req_created_idx", "req_table_visit_idx"})
        self.assertEqual([i.name for i in ChangeLog._meta.indexes], ["log_created_idx"])


class RateLimitTests(TestCase):
    def test_window_is_fixed_and_expires(self):
        from unittest import mock
        from . import ratelimit
        with mock.patch("operations.ratelimit.time.time", return_value=1000.0):
            self.assertEqual([ratelimit.hit("k1", 600) for _ in range(3)], [1, 2, 3])
        with mock.patch("operations.ratelimit.time.time", return_value=1500.0):
            self.assertEqual(ratelimit.hit("k1", 600), 4)          # окно не продлевается новыми событиями
            self.assertEqual(ratelimit.count("k1", 600), 4)
        with mock.patch("operations.ratelimit.time.time", return_value=1601.0):
            self.assertEqual(ratelimit.count("k1", 600), 0)        # окно закончилось
            self.assertEqual(ratelimit.hit("k1", 600), 1)

    def test_parallel_hits_are_not_lost_on_file_cache(self):
        import threading
        from django.core.cache import caches
        from django.test.utils import override_settings as override
        from . import ratelimit
        with tempfile.TemporaryDirectory() as tmp:
            file_cache = {"default": {"BACKEND": "django.core.cache.backends.filebased.FileBasedCache", "LOCATION": tmp}}
            with override(CACHES=file_cache):
                results = []
                threads = [threading.Thread(target=lambda: results.append(ratelimit.hit("burst", 600))) for _ in range(30)]
                [t.start() for t in threads]
                [t.join() for t in threads]
                self.assertEqual(sorted(results), list(range(1, 31)))


@override_settings(PUBLIC_REQUEST_LIMIT=1000, REQUEST_NOTIFICATION_EMAIL="")
class PublicValidationV19Tests(TestCase):
    def setUp(self):
        cache.clear()
        self.now = timezone.make_aware(datetime(2026, 12, 17, 18, 30))
        clock = patch("django.utils.timezone.now", return_value=self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.url = reverse("create_public_request")

    def post(self, **overrides):
        return self.client.post(self.url, json.dumps(valid_payload(**overrides)), content_type="application/json")

    def test_strict_consent(self):
        for value in (False, None, "false", "0", 0, 2, [], {}, 1.0, "yes"):
            with self.subTest(value=value):
                self.assertEqual(self.post(consent=value).status_code, 400)
        for value in (True, 1, "1", "true"):
            self.assertEqual(self.post(consent=value).status_code, 201)
        self.assertEqual(GuestRequest.objects.count(), 4)

    def test_invalid_values_are_not_silently_coerced(self):
        for case in ({"name": None}, {"name": []}, {"phone": 79000000000},
                     {"people": 0}, {"people": -1}, {"people": False}, {"people": 1.5},
                     {"people": "1.0"}, {"people": ""}, {"people": None},
                     {"duration": 0}, {"duration": False}, {"duration": 60.5},
                     {"duration": "120000"}, {"comment": "x" * 3001}, {"name": "x" * 121}):
            with self.subTest(case=case):
                self.assertEqual(self.post(**case).status_code, 400)
        self.assertFalse(GuestRequest.objects.exists())

    def test_required_date_time_and_guests(self):
        for case in ({"date": None}, {"date": ""}, {"date": []}, {"time": None},
                     {"time": ""}, {"time": {}}, {"people": None},
                     {"service": "banquet", "guests": None}):
            with self.subTest(case=case):
                self.assertEqual(self.post(**case).status_code, 400)
        self.assertEqual(self.post(service="banquet", guests=30, time=None).status_code, 201)
        self.assertEqual(GuestRequest.objects.get().guests, 30)

    def test_working_hours_by_weekday(self):
        for day, visit, expected in (
                ("2026-12-18", "12:00", 201), ("2026-12-18", "00:00", 201), ("2026-12-18", "01:59", 400),
                ("2026-12-18", "02:00", 400), ("2026-12-18", "03:30", 400),
                ("2026-12-19", "23:59", 201), ("2026-12-19", "00:00", 201),
                ("2026-12-20", "21:00", 201), ("2026-12-20", "22:59", 400), ("2026-12-20", "23:00", 400),
                ("2026-12-20", "01:00", 400), ("2026-12-21", "19:00", 400),
                ("2026-12-22", "11:59", 400), ("2026-12-17", "18:29", 400),
                ("2026-12-17", "18:30", 201), ("9999-12-31", "01:00", 400)):
            with self.subTest(day=day, visit=visit):
                self.assertEqual(self.post(date=day, time=visit).status_code, expected)

    def test_night_booking_uses_business_date(self):
        now = timezone.make_aware(datetime(2026, 12, 19, 0, 30))
        with patch("django.utils.timezone.now", return_value=now):
            self.assertEqual(self.post(date="2026-12-18", time="01:00", duration=60).status_code, 201)
            self.assertEqual(self.post(date="2026-12-18", time="00:00").status_code, 400)
            self.assertEqual(self.post(date="2026-12-18", time="23:00").status_code, 400)

    @override_settings(STORAGES=PLAIN_STATIC)
    def test_site_serves_business_date_minimum(self):
        now = timezone.make_aware(datetime(2026, 12, 19, 1, 0))
        with patch("django.utils.timezone.now", return_value=now):
            response = self.client.get(reverse("home"))
        self.assertContains(response, 'min="2026-12-18"', count=2)


@override_settings(STORAGES=PLAIN_STATIC)
class HallConcurrencyV19Tests(TestCase):
    def setUp(self):
        self.user = make_user("hall-admin-v19", "Главный администратор")
        self.client.force_login(self.user)
        self.table = HallTable.objects.get(label="40")
        self.other = HallTable.objects.get(label="41")
        self.day = business_date()

    def make(self, table=None, **extra):
        data = {"service": "table", "name": "Тестовый гость", "phone": "+79000000000",
                "status": "confirmed", "visit_date": self.day, "visit_time": "18:00", "table": table}
        data.update(extra)
        return GuestRequest.objects.get(pk=GuestRequest.objects.create(**data).pk)

    def seat(self, item, action, table=None, version=None, follow=True):
        data = {"request": item.pk, "action": action, "version": item.updated_at.isoformat() if version is None else version}
        if table:
            data["table"] = table.pk
        return self.client.post(reverse("hall_seat"), data, follow=follow)

    def test_join_updates_version_and_warns_about_overlap(self):
        item = self.make(self.table)
        self.make(self.other, name="Другая бронь")
        old_version = item.updated_at
        page = self.seat(item, "join", self.other)
        item.refresh_from_db()
        self.assertFalse(item.extra_tables.filter(pk=self.other.pk).exists())
        self.assertEqual(item.updated_at, old_version)
        page = self.client.post(reverse("hall_seat"), {"request": item.pk, "action": "join", "table": self.other.pk,
                                                    "version": old_version.isoformat(), "confirm_conflict": "1"}, follow=True)
        item.refresh_from_db()
        self.assertTrue(item.extra_tables.filter(pk=self.other.pk).exists())
        self.assertGreater(item.updated_at, old_version)
        self.assertTrue(any("пересекающиеся" in str(m) for m in page.context["messages"]))
        # Повторный клик со старой версией не может отсоединить стол.
        self.seat(item, "join", self.other, old_version.isoformat())
        self.assertTrue(item.extra_tables.filter(pk=self.other.pk).exists())
        before_detach = item.updated_at
        page = self.seat(item, "join", self.other)
        item.refresh_from_db()
        self.assertFalse(item.extra_tables.exists())
        self.assertGreater(item.updated_at, before_detach)

    def test_prevents_double_seating_on_primary_and_extra_tables(self):
        item = self.make(self.table)
        existing = self.make(self.other, shift_state="seated")
        existing.extra_tables.add(self.table)
        page = self.seat(item, "seated")
        item.refresh_from_db()
        self.assertEqual(item.shift_state, "")
        self.assertTrue(any("уже занят" in str(m) for m in page.context["messages"]))

    def test_join_and_move_cannot_occupy_another_live_table(self):
        item = self.make(self.table, shift_state="seated")
        self.make(self.other, shift_state="bill")
        self.seat(item, "join", self.other)
        self.assertFalse(item.extra_tables.exists())
        self.client.post(reverse("set_request_table", args=[item.pk]), {"table": self.other.pk})
        item.refresh_from_db()
        self.assertEqual(item.table_id, self.table.pk)
        result = self.client.post(reverse("request_detail", args=[item.pk]), {
            "version": item.updated_at.isoformat(), "service": "table", "name": item.name, "phone": item.phone,
            "visit_date": item.visit_date.isoformat(), "visit_time": "18:00", "guests": 2, "table": self.other.pk,
        })
        self.assertContains(result, "Стол уже занят другими гостями")
        item.refresh_from_db()
        self.assertEqual(item.table_id, self.table.pk)

    def test_stale_assignment_and_status_do_not_overwrite_newer_change(self):
        item = self.make()
        version = item.updated_at.isoformat()
        url = reverse("set_request_table", args=[item.pk])
        self.client.post(url, {"table": self.table.pk, "version": version})
        self.client.post(url, {"table": self.other.pk, "version": version})
        self.client.post(reverse("update_request_status", args=[item.pk]), {"status": "cancelled", "version": version})
        item.refresh_from_db()
        self.assertEqual(item.table_id, self.table.pk)
        self.assertEqual(item.status, "confirmed")

    def test_unassign_in_detail_clears_live_state_and_joined_tables(self):
        item = self.make(self.table, shift_state="seated")
        item.extra_tables.add(self.other)
        result = self.client.post(reverse("request_detail", args=[item.pk]), {
            "version": item.updated_at.isoformat(), "service": "table", "name": item.name, "phone": item.phone,
            "visit_date": item.visit_date.isoformat(), "visit_time": "18:00", "guests": 2, "table": "",
        })
        self.assertEqual(result.status_code, 302)
        item.refresh_from_db()
        self.assertIsNone(item.table_id)
        self.assertEqual(item.shift_state, "")
        self.assertFalse(item.extra_tables.exists())

    def test_close_clears_live_state_and_prevents_stale_seating(self):
        item = self.make(self.table, shift_state="seated")
        self.client.post(reverse("update_request_status", args=[item.pk]), {"status": "cancelled"})
        item.refresh_from_db()
        self.assertEqual(item.shift_state, "")
        self.seat(item, "seated")
        item.refresh_from_db()
        self.assertEqual(item.status, "cancelled")
        self.assertEqual(item.shift_state, "")

    def test_layout_version_blocks_lost_update(self):
        url = reverse("hall")
        a = self.client.get(url).context["hall_data"]
        b = self.client.get(url).context["hall_data"]
        rows = [dict(t) for t in a["tables"]]
        rows[0]["seats"] = 6
        save = reverse("hall_save")
        data = {"tables": rows, "deleted": [], "version": a["layoutVersion"]}
        self.assertEqual(self.client.post(save, json.dumps(data), content_type="application/json").status_code, 200)
        stale_rows = [dict(t) for t in b["tables"]]
        stale_rows[1]["seats"] = 5
        data = {"tables": stale_rows, "deleted": [], "version": b["layoutVersion"]}
        self.assertEqual(self.client.post(save, json.dumps(data), content_type="application/json").status_code, 409)
        self.assertEqual(HallTable.objects.get(pk=rows[0]["id"]).seats, 6)
        self.assertNotEqual(HallTable.objects.get(pk=stale_rows[1]["id"]).seats, 5)
        del data["version"]
        self.assertEqual(self.client.post(save, json.dumps(data), content_type="application/json").status_code, 409)

    def test_hall_includes_version_and_script_dependency(self):
        item = self.make(self.table)
        page = self.client.get(reverse("hall"))
        self.assertEqual(page.context["hall_data"]["bookings"][self.table.pk][0]["version"], item.updated_at.isoformat())
        html = page.content.decode()
        self.assertLess(html.index("hall-time.js"), html.index("hall.js"))

    def test_bad_date_does_not_crash_hall(self):
        for value in ("2026-02-30", "0001-01-01", "9999-12-31"):
            self.assertEqual(self.client.get(reverse("hall") + "?date=" + value).status_code, 200)


@override_settings(STORAGES=PLAIN_STATIC)
class HallScheduleV20Tests(TestCase):
    def setUp(self):
        self.op = make_user("schedule-op", "Администратор")
        self.table = HallTable.objects.get(label="40")
        self.other = HallTable.objects.get(label="41")
        self.table.seats = 6
        self.table.save(update_fields=["seats"])
        self.day = timezone.localdate() + timedelta(days=2)
        self.client.force_login(self.op)
        self.url = reverse("hall_snapshot") + "?date=" + self.day.isoformat()

    def make(self, time="18:00", **extra):
        data = {"service": "table", "name": "Проверка календаря", "phone": "+79000000000",
                "status": "confirmed", "visit_date": self.day, "visit_time": time, "duration_minutes": 120,
                "table": self.table, "guests": 2}
        data.update(extra)
        return GuestRequest.objects.create(**data)

    def test_snapshot_auth_and_no_cache(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(make_user("no-hall-rights"))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.force_login(self.op)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertTrue(response.json()["canAssign"])
        self.assertFalse(response.json()["canEdit"])
        self.assertEqual(self.client.post(self.url).status_code, 405)

    def test_snapshot_reflects_updates_and_versions(self):
        item = self.make()
        first = self.client.get(self.url).json()
        self.assertEqual(first["bookings"][str(self.table.pk)][0]["start"], 1080)
        self.assertEqual(first["bookings"][str(self.table.pk)][0]["end"], 1200)
        item.visit_time = "19:30"
        item.save()
        second = self.client.get(self.url).json()
        entry = second["bookings"][str(self.table.pk)][0]
        self.assertEqual(entry["start"], 1170)
        self.assertEqual(entry["end"], 1290)
        self.assertNotEqual(entry["version"], first["bookings"][str(self.table.pk)][0]["version"])
        self.assertEqual(second["snapshotUrl"], reverse("hall_snapshot"))

    def test_night_and_extra_tables_and_adjacent_intervals(self):
        item = self.make("01:00", duration_minutes=120)
        item.extra_tables.add(self.other)
        previous = self.make("03:30", duration_minutes=480, visit_date=self.day - timedelta(days=1))
        next_item = self.make("04:00", visit_date=self.day + timedelta(days=1))
        self.make("13:00", visit_date=self.day - timedelta(days=1))  # не может пересечься
        self.make("19:00", status="cancelled")
        data = self.client.get(self.url).json()
        for table in (self.table, self.other):
            entry = data["bookings"][str(table.pk)][0]
            self.assertEqual(entry["id"], item.pk)
            self.assertEqual(entry["start"], 1500)
            self.assertEqual(entry["end"], 1620)
        adjacent = {b["id"]: b for b in data["adjacent"][str(self.table.pk)]}
        self.assertEqual(set(adjacent), {previous.pk, next_item.pk})
        self.assertEqual(adjacent[previous.pk]["start"], 210)
        self.assertEqual(adjacent[previous.pk]["end"], 690)
        self.assertEqual(adjacent[next_item.pk]["start"], 1680)

    def test_does_not_expose_hidden_table_to_viewer(self):
        self.table.is_active = False
        self.table.save(update_fields=["is_active"])
        self.make()
        data = self.client.get(self.url).json()
        self.assertNotIn(str(self.table.pk), data["bookings"])
        self.assertNotIn(self.table.pk, [t["id"] for t in data["tables"]])

    def test_prefill_booking_from_selected_slot(self):
        response = self.client.get(reverse("request_new"), {"table": self.table.pk, "date": self.day.isoformat(),
                                                         "time": "19:30", "guests": "5", "duration": "90", "free": "1"})
        initial = response.context["form"].initial
        self.assertEqual(initial["table"], self.table)
        self.assertEqual(initial["guests"], 5)
        self.assertEqual(initial["duration_minutes"], 90)
        self.assertTrue(response.context["free_mode"])

    def payload(self, **extra):
        data = {"service": "table", "name": "Новая бронь", "phone": "+79000000000", "visit_date": self.day.isoformat(),
                "visit_time": "18:00", "duration_minutes": 120, "guests": 4, "table": self.table.pk}
        data.update(extra)
        return data

    def test_free_mode_refuses_new_overlap_inside_transaction(self):
        self.make("19:30")
        response = self.client.post(reverse("request_new") + "?free=1", self.payload())
        self.assertContains(response, "пересекающиеся")
        self.assertEqual(GuestRequest.objects.count(), 1)
        # Ручная бронь с пересечением требует отдельного подтверждения.
        self.assertEqual(self.client.post(reverse("request_new"), self.payload()).status_code, 200)
        self.assertEqual(GuestRequest.objects.count(), 1)
        self.assertEqual(self.client.post(reverse("request_new"), self.payload(confirm_conflict="1")).status_code, 302)
        self.assertEqual(GuestRequest.objects.count(), 2)

    def test_free_mode_exact_boundary_and_capacity(self):
        self.make("16:00")
        too_many = self.client.post(reverse("request_new") + "?free=1", self.payload(guests=7))
        self.assertContains(too_many, "превышает вместимость")
        self.assertEqual(GuestRequest.objects.count(), 1)
        self.assertEqual(self.client.post(reverse("request_new") + "?free=1", self.payload()).status_code, 302)
        self.assertEqual(GuestRequest.objects.count(), 2)

    def test_free_mode_refuses_unknown_time_or_neighboring_overlap(self):
        self.make(None)
        response = self.client.post(reverse("request_new") + "?free=1", self.payload())
        self.assertContains(response, "время не указано")
        GuestRequest.objects.all().delete()
        self.make("04:30", visit_date=self.day + timedelta(days=1))
        response = self.client.post(reverse("request_new") + "?free=1", self.payload(visit_time="03:30", duration_minutes=120))
        self.assertContains(response, "пересекающиеся")
        GuestRequest.objects.all().delete()
        self.make(None, visit_date=self.day + timedelta(days=1))
        response = self.client.post(reverse("request_new") + "?free=1", self.payload(visit_time="03:30", duration_minutes=120))
        self.assertContains(response, "В следующей смене")

    def test_free_mode_overdue_guest_and_early_seating(self):
        now = timezone.make_aware(datetime(2026, 12, 18, 20, 0))
        with patch("django.utils.timezone.now", return_value=now):
            self.day = business_date()
            self.make("16:00", shift_state="seated")
            response = self.client.post(reverse("request_new") + "?free=1", self.payload(visit_time="21:00"))
            self.assertContains(response, "время освобождения не подтверждено")
            GuestRequest.objects.all().delete()
            self.make("21:00", shift_state="seated")
            response = self.client.post(reverse("request_new") + "?free=1", self.payload(visit_time="20:00", duration_minutes=30))
            self.assertContains(response, "фактически занят")
