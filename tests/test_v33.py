"""Role-specific mobile workspace, shift handoffs and personal notifications."""
from datetime import datetime, time, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from operations.booking import business_date
from operations.models import (GuestRequest, HallOccupancy, HallTable, MenuGroup, MenuItem,
                               MenuSection, ShiftTable, StaffNotice, StaffShift)
from operations.roles import ADMIN, BARTENDER, CHIEF, WAITER
from operations.tests import PLAIN_STATIC
from operations.views import version_of

User = get_user_model()


@override_settings(STORAGES=PLAIN_STATIC)
class StaffExperienceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for name, role in (("chief33", CHIEF), ("manager33", ADMIN), ("waiter33", WAITER),
                           ("waiterother33", WAITER), ("bar33", BARTENDER)):
            employee = User.objects.create_user(username=name, is_staff=True)
            employee.groups.add(Group.objects.get(name=role))
            setattr(cls, name.split("33")[0], employee)
        cls.ordinary = User.objects.create_user(username="ordinary33", is_staff=True)
        cls.table, cls.other, cls.free, cls.fourth = list(HallTable.objects.filter(is_active=True, kind="table")[:4])
        cls.shift = StaffShift.objects.create(employee=cls.waiter)
        cls.other_shift = StaffShift.objects.create(employee=cls.waiterother)
        cls.assignment = ShiftTable.objects.create(shift=cls.shift, table=cls.table)
        cls.other_assignment = ShiftTable.objects.create(shift=cls.other_shift, table=cls.other)

    def visit(self, table=None, **data):
        defaults = {
            "service": "table", "name": "PRIVATE_CUSTOMER_33", "phone": "+79999999999",
            "comment": "SECRET_COMMENT_33", "staff_note": "SECRET_STAFF_33",
            "visit_date": business_date(), "visit_time": time(18), "guests": 3,
            "status": "confirmed", "table": table or self.table,
        }
        defaults.update(data)
        return GuestRequest.objects.create(**defaults)

    def post_workspace(self, action, **data):
        return self.client.post(reverse("workspace"), {"action": action, **data})

    def test_waiter_cards_are_deduplicated_scoped_and_anonymized(self):
        own = self.visit()
        partial = self.visit()
        partial.extra_tables.add(self.other)
        foreign = self.visit(self.other)
        future = self.visit(visit_date=business_date() + timedelta(days=1))
        finished = self.visit(status="completed")
        pending = self.visit(status="new")
        self.client.force_login(self.waiter)
        response = self.client.get(reverse("workspace"))
        self.assertEqual(response.status_code, 200)
        rows = {r["id"]: r for r in response.context["service_rows"]}
        self.assertEqual(set(rows), {own.pk, partial.pk, pending.pk})
        self.assertEqual(response.context["service_counts"]["review"], 2)
        self.assertEqual(response.context["service_counts"]["waiting"], 1)
        self.assertTrue(rows[own.pk]["can_arrive"])
        self.assertFalse(rows[partial.pk]["can_arrive"])
        self.assertFalse(rows[pending.pk]["can_arrive"])
        self.assertContains(response, "Не все столы этой брони закреплены")
        for value in ("PRIVATE_CUSTOMER_33", "+79999999999", "SECRET_COMMENT_33", "SECRET_STAFF_33"):
            self.assertNotContains(response, value)
        for hidden in (foreign, future, finished):
            self.assertNotContains(response, f'data-booking="{hidden.pk}"')
        filtered = self.client.get(reverse("workspace"), {"service_filter": "review"})
        self.assertEqual({r["id"] for r in filtered.context["service_rows"]}, {partial.pk, pending.pk})
        self.assertEqual(filtered.context["service_counts"]["all"], 3)
        self.assertIn("no-store", response.headers["Cache-Control"])

    def test_waiter_workspace_service_actions_return_to_filter(self):
        item = self.visit()
        self.client.force_login(self.waiter)
        url = reverse("hall_seat")
        target = reverse("workspace") + "?service_filter=all"
        for action, state, status in (
            ("seated", "seated", "confirmed"), ("bill", "bill", "confirmed"), ("free", "", "completed"),
        ):
            res = self.client.post(url, {
                "action": action, "request": item.pk, "version": version_of(item), "return_to": target,
            })
            self.assertRedirects(res, target, fetch_redirect_response=False)
            item.refresh_from_db()
            self.assertEqual((item.shift_state, item.status), (state, status))
        self.assertTrue(HallOccupancy.objects.filter(request=item, ended_at__isnull=False).exists())
        self.assertEqual(self.client.get(reverse("workspace")).context["service_counts"]["all"], 0)

    def test_foreign_or_reassigned_booking_cannot_be_served_from_workspace(self):
        item = self.visit()
        self.client.force_login(self.waiter)
        data = {"action": "seated", "request": item.pk, "version": version_of(item),
                "return_to": reverse("workspace")}
        partial = self.visit()
        partial.extra_tables.add(self.other)
        self.assertEqual(self.client.post(reverse("hall_seat"), {**data, "request": partial.pk,
            "version": version_of(partial)}).status_code, 403)
        self.assignment.active = False
        self.assignment.save(update_fields=["active"])
        ShiftTable.objects.create(shift=self.other_shift, table=self.table)
        self.assertEqual(self.client.post(reverse("hall_seat"), data).status_code, 403)
        item.refresh_from_db()
        self.assertEqual(item.shift_state, "")
        self.assertEqual(self.client.get(reverse("workspace")).context["service_rows"], [])

    def test_overnight_rows_sort_in_business_day_order(self):
        now = timezone.make_aware(datetime(2031, 1, 4, 0, 15))
        with patch("django.utils.timezone.now", return_value=now):
            first = self.visit(visit_time=time(23))
            second = self.visit(visit_time=time(1))
            self.client.force_login(self.waiter)
            rows = self.client.get(reverse("workspace")).context["service_rows"]
            self.assertEqual([r["id"] for r in rows], [first.pk, second.pk])
            self.assertTrue(rows[1]["night"])

    def test_manager_has_queue_and_chief_has_extra_links(self):
        new = self.visit(status="new", name="Manager queue visible")
        self.visit(status="new", is_walkin=True)
        self.visit(status="completed")
        self.client.force_login(self.manager)
        page = self.client.get(reverse("workspace"))
        self.assertEqual(page.context["manager_counts"]["new"], 1)
        self.assertEqual([q.pk for q in page.context["manager_queue"]], [new.pk])
        self.assertContains(page, "Manager queue visible")
        self.assertNotContains(page, reverse("employees"))
        self.client.force_login(self.chief)
        page = self.client.get(reverse("workspace"))
        self.assertContains(page, reverse("employees"))
        self.assertContains(page, reverse("venue_settings"))
        self.assertContains(page, reverse("analytics"))

    def test_bulk_assignment_is_atomic_and_idempotent(self):
        self.client.force_login(self.waiter)
        data = {"shift": self.other_shift.pk, "table": [self.free.pk, self.fourth.pk]}
        self.assertEqual(self.post_workspace("assign_many", **data).status_code, 403)
        self.client.force_login(self.manager)
        conflict = {"shift": self.shift.pk, "table": [self.free.pk, self.other.pk]}
        self.assertEqual(self.post_workspace("assign_many", **conflict).status_code, 302)
        self.assertFalse(ShiftTable.objects.filter(table=self.free, active=True).exists())
        self.assertFalse(StaffNotice.objects.exists())
        self.assertEqual(self.post_workspace("assign_many", **data).status_code, 302)
        self.assertEqual(ShiftTable.objects.filter(shift=self.other_shift, active=True).count(), 3)
        self.assertEqual(StaffNotice.objects.filter(recipient=self.waiterother).count(), 1)
        self.assertEqual(self.post_workspace("assign_many", **data).status_code, 302)
        self.assertEqual(StaffNotice.objects.filter(recipient=self.waiterother).count(), 1)
        self.assertEqual(ShiftTable.objects.filter(shift=self.other_shift, active=True).count(), 3)

    def test_bulk_handoff_requires_exact_current_assignments(self):
        extra = ShiftTable.objects.create(shift=self.shift, table=self.free)
        self.client.force_login(self.manager)
        data = {"source_shift": self.shift.pk, "shift": self.other_shift.pk, "assignment": [self.assignment.pk]}
        self.assertEqual(self.post_workspace("transfer_all", **data).status_code, 302)
        self.assertEqual(ShiftTable.objects.filter(shift=self.shift, active=True).count(), 2)
        self.assertFalse(StaffNotice.objects.exists())
        data["assignment"].append(extra.pk)
        self.assertEqual(self.post_workspace("transfer_all", **data).status_code, 302)
        self.assertEqual(ShiftTable.objects.filter(shift=self.shift, active=True).count(), 0)
        self.assertEqual(ShiftTable.objects.filter(shift=self.shift, active=False).count(), 2)
        self.assertEqual(ShiftTable.objects.filter(shift=self.other_shift, active=True).count(), 3)
        self.assertEqual(StaffNotice.objects.filter(recipient=self.waiter).count(), 1)
        self.assertEqual(StaffNotice.objects.filter(recipient=self.waiterother).count(), 1)
        self.post_workspace("transfer_all", **data)
        self.assertEqual(StaffNotice.objects.count(), 2)

    def test_operational_notices_are_recipient_scoped_and_csrf_protected(self):
        a = StaffNotice.objects.create(recipient=self.waiter, message="PRIVATE_ONE")
        b = StaffNotice.objects.create(recipient=self.waiterother, message="PRIVATE_TWO")
        self.client.force_login(self.waiter)
        page = self.client.get(reverse("personal_notices"))
        self.assertContains(page, "PRIVATE_ONE")
        self.assertNotContains(page, "PRIVATE_TWO")
        self.assertEqual(self.client.get(reverse("personal_notice_count")).json(), {"unread": 1})
        self.assertEqual(self.client.get(reverse("personal_notice_read", args=[a.pk])).status_code, 405)
        self.assertEqual(self.client.post(reverse("personal_notice_read", args=[b.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("personal_notice_read_all")).status_code, 302)
        a.refresh_from_db()
        b.refresh_from_db()
        self.assertIsNotNone(a.read_at)
        self.assertIsNone(b.read_at)
        self.assertEqual(self.client.get(reverse("personal_notice_count")).json(), {"unread": 0})
        secured = Client(enforce_csrf_checks=True)
        secured.force_login(self.waiter)
        self.assertEqual(secured.post(reverse("personal_notice_read_all")).status_code, 403)
        self.client.force_login(self.ordinary)
        self.assertEqual(self.client.get(reverse("personal_notices")).status_code, 403)

    def test_single_transfer_and_force_close_notify_recipients(self):
        self.client.force_login(self.manager)
        data = {"shift": self.other_shift.pk, "table": self.table.pk, "assignment": self.assignment.pk}
        self.post_workspace("transfer", **data)
        self.assertEqual(StaffNotice.objects.filter(recipient=self.waiter).count(), 1)
        self.assertEqual(StaffNotice.objects.filter(recipient=self.waiterother).count(), 1)
        self.post_workspace("force_close", shift=self.other_shift.pk)
        self.assertEqual(StaffNotice.objects.filter(recipient=self.waiterother).count(), 2)
        self.assertFalse(ShiftTable.objects.filter(shift=self.other_shift, active=True).exists())

    def test_history_is_limited_to_own_shifts_for_non_managers(self):
        own = StaffShift.objects.create(employee=self.waiter, ended_at=timezone.now())
        other = StaffShift.objects.create(employee=self.waiterother, ended_at=timezone.now())
        self.client.force_login(self.waiter)
        response = self.client.get(reverse("shift_history"), {"employee": self.waiterother.pk})
        self.assertEqual([x.pk for x in response.context["page"]], [own.pk])
        self.client.force_login(self.manager)
        response = self.client.get(reverse("shift_history"), {"employee": self.waiterother.pk})
        self.assertEqual([x.pk for x in response.context["page"]], [other.pk])
        self.assertEqual(self.client.get(reverse("shift_history"), {"date_from": "bad"}).status_code, 400)


@override_settings(STORAGES=PLAIN_STATIC)
class BartenderExperienceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.bar = User.objects.create_user(username="bar-menu33", is_staff=True)
        cls.bar.groups.add(Group.objects.get(name=BARTENDER))
        cls.waiter = User.objects.create_user(username="waiter-menu33", is_staff=True)
        cls.waiter.groups.add(Group.objects.get(name=WAITER))
        group = MenuGroup.objects.create(title="v33 menu")
        section = MenuSection.objects.create(group=group, title="v33 drinks")
        cls.item = MenuItem.objects.create(section=section, name="Зелёный v33 тест", price=120)
        cls.hidden = MenuItem.objects.create(section=section, name="Зелёный v33 hidden", is_visible=False)
        hidden_group = MenuGroup.objects.create(title="v33 hidden", is_visible=False)
        hidden_section = MenuSection.objects.create(group=hidden_group, title="v33 hidden")
        cls.hidden_parent = MenuItem.objects.create(section=hidden_section, name="Зелёный v33 parent")

    def test_casefold_search_excludes_hidden_and_returns_to_toolbar(self):
        self.client.force_login(self.bar)
        page = self.client.get(reverse("workspace"), {"q": "ЗЕЛЕНЫЙ V33", "menu_status": "all"})
        self.assertContains(page, self.item.name)
        self.assertNotContains(page, self.hidden.name)
        self.assertNotContains(page, self.hidden_parent.name)
        self.assertEqual(page.context["page"].paginator.count, 1)
        target = page.context["menu_return"]
        url = reverse("staff_menu_stop", args=[self.item.pk])
        res = self.client.post(url, {"state": "stop", "version": self.item.updated_at.isoformat(), "return_to": target})
        self.assertRedirects(res, target, fetch_redirect_response=False)
        self.item.refresh_from_db()
        self.assertTrue(self.item.is_stopped)
        stop_page = self.client.get(reverse("workspace"), {"menu_status": "stopped", "q": "v33 тест"})
        self.assertContains(stop_page, "Вернуть в меню")
        res = self.client.post(url, {"state": "resume", "version": self.item.updated_at.isoformat(),
                                     "return_to": stop_page.context["menu_return"]})
        self.assertEqual(res.status_code, 302)
        self.item.refresh_from_db()
        self.assertFalse(self.item.is_stopped)
        self.client.force_login(self.waiter)
        self.assertEqual(self.client.post(url, {"state": "stop", "version": self.item.updated_at.isoformat()}).status_code, 403)

    def test_return_url_is_allowlisted_and_stale_stop_does_not_change_item(self):
        self.client.force_login(self.bar)
        url = reverse("staff_menu_stop", args=[self.item.pk])
        for malicious in ("https://example.com/", "//example.com/", "/staff/workspace/\n", "/api/requests/", "/staff/workspace/#x"):
            r = self.client.post(url, {"state": "stop", "version": "stale", "return_to": malicious})
            self.assertRedirects(r, reverse("staff_menu"), fetch_redirect_response=False)
        self.item.refresh_from_db()
        self.assertFalse(self.item.is_stopped)
