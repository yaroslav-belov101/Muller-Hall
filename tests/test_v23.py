import json
from datetime import time, timedelta
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from operations.booking import business_date
from operations.models import BookingNotice, Customer, GuestRequest, HallTable, MenuItem
from operations.roles import ADMIN, BARTENDER, CHIEF, WAITER
from operations.tests import PLAIN_STATIC, valid_payload
from operations.views import status_url, version_of

User = get_user_model()


@override_settings(STORAGES=PLAIN_STATIC, REQUEST_NOTIFICATION_EMAIL="")
class V23Tests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for attr, role in (("chief", CHIEF), ("admin", ADMIN), ("bar", BARTENDER), ("waiter", WAITER)):
            user = User.objects.create_user(username=attr, is_staff=True, password="Strong-test-pass-27!")
            user.groups.add(Group.objects.get(name=role))
            setattr(cls, attr, user)
        cls.root = User.objects.create_superuser(username="system", password="Strong-test-pass-99!")
        cls.table = HallTable.objects.get(label="40")

    def setUp(self):
        cache.clear()
        self.item = GuestRequest.objects.create(service="table", name="Секретный гость", phone="+7 (900) 000-00-01",
            visit_date=business_date(), visit_time=time(18), table=self.table, status="confirmed", guests=3,
            comment="Приватный комментарий", staff_note="Приватная заметка")
        self.client.force_login(self.chief)

    def test_positions_and_landing(self):
        self.assertEqual(set(Group.objects.values_list("name", flat=True)), {CHIEF, ADMIN, BARTENDER, WAITER})
        for user, landing in ((self.bar, "staff_menu"), (self.waiter, "hall")):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)
            for route in ("request_list", "customer_list", "employees", "notifications", "change_log", "export_requests"):
                self.assertEqual(self.client.get(reverse(route)).status_code, 403, route)
            self.assertEqual(self.client.get(reverse("request_detail", args=[self.item.pk])).status_code, 403)
        self.client.force_login(self.admin)
        for route in ("customer_list", "notifications", "staff_menu", "hall", "request_list"):
            self.assertEqual(self.client.get(reverse(route)).status_code, 200, route)
        for route in ("employees", "change_log", "export_requests"):
            self.assertEqual(self.client.get(reverse(route)).status_code, 403, route)
        self.assertEqual(self.client.get(reverse("staff_menu_add", args=["item"])).status_code, 403)

    def test_direct_permissions_and_multiple_duties_do_not_escalate(self):
        self.bar.user_permissions.add(Permission.objects.get(codename="change_guestrequest"))
        self.client.force_login(self.bar)
        self.assertEqual(self.client.post(reverse("update_request_status", args=[self.item.pk]), {"status": "cancelled"}).status_code, 403)
        self.bar.groups.add(Group.objects.get(name=ADMIN))
        self.client.force_login(User.objects.get(pk=self.bar.pk))
        self.assertEqual(self.client.get(reverse("staff_menu")).status_code, 403)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 403)

    def test_bar_stoplist_but_not_hall_or_prices(self):
        self.client.force_login(self.bar)
        dish = MenuItem.objects.first()
        self.assertEqual(self.client.get(reverse("hall")).status_code, 403)
        self.assertEqual(self.client.post(reverse("staff_menu_stop", args=[dish.pk]), {
            "version": dish.updated_at.isoformat(), "state": "stop"}).status_code, 302)
        dish.refresh_from_db()
        self.assertTrue(dish.is_stopped)
        self.assertEqual(self.client.get(reverse("staff_menu_edit", args=["item", dish.pk])).status_code, 403)

    def test_waiter_snapshot_contains_no_contacts_or_notes(self):
        self.client.force_login(self.waiter)
        res = self.client.get(reverse("hall_snapshot"))
        self.assertEqual(res.status_code, 200)
        row = res.json()["bookings"][str(self.table.pk)][0]
        self.assertEqual(row["name"], f"Бронь №{self.item.pk}")
        for field in ("phone", "comment", "staff_note", "url", "assign_url", "event_type"):
            self.assertEqual(row[field], "")
        self.assertTrue(res.json()["canServe"])
        self.assertFalse(res.json()["canAssign"])
        self.assertNotContains(res, "Секретный гость")
        html = self.client.get(reverse("hall"))
        self.assertNotContains(html, "Приватная заметка")

    def test_waiter_only_current_confirmed_service(self):
        self.client.force_login(self.waiter)
        from operations.models import StaffShift, ShiftTable
        shift = StaffShift.objects.create(employee=self.waiter)
        ShiftTable.objects.create(shift=shift, table=self.table)
        url = reverse("hall_seat")
        def act(action, item=None):
            obj = item or self.item
            obj.refresh_from_db()
            return self.client.post(url, {"request": obj.pk, "action": action, "version": version_of(obj), "table": self.table.pk})
        self.assertEqual(act("free").status_code, 403)
        self.assertEqual(act("join").status_code, 403)
        self.assertEqual(act("walkin").status_code, 403)
        self.assertEqual(act("seated").status_code, 302)
        self.item.refresh_from_db()
        self.assertEqual(self.item.shift_state, "seated")
        self.assertEqual(act("bill").status_code, 302)
        self.assertEqual(act("free").status_code, 302)
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, "completed")
        future = GuestRequest.objects.create(service="table", name="Future", phone="+79000000011", table=self.table,
            visit_date=business_date()+timedelta(days=1), visit_time=time(19), status="confirmed")
        self.assertEqual(act("seated", future).status_code, 403)
        future.visit_date = business_date()
        future.status = "new"
        future.save()
        self.assertEqual(act("seated", future).status_code, 403)

    def test_employee_add_and_role_update_no_escalation(self):
        url = reverse("employee_add")
        payload = {"username": "newwaiter", "first_name": "Иван", "role": WAITER, "active": "on",
                   "password1": "Strong-test-pass-231!", "password2": "Strong-test-pass-231!"}
        self.assertEqual(self.client.get(url).status_code, 200)
        response = self.client.post(url, payload)
        self.assertEqual(response.status_code, 302)
        employee = User.objects.get(username="newwaiter")
        self.assertTrue(employee.is_staff and employee.check_password(payload["password1"]))
        self.assertEqual(list(employee.groups.values_list("name", flat=True)), [WAITER])
        self.assertEqual(self.client.get(reverse("employee_edit", args=[self.chief.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("employee_edit", args=[self.root.pk])).status_code, 403)
        invalid = self.client.post(url, {**payload, "username": "escalate", "role": CHIEF})
        self.assertEqual(invalid.status_code, 200)
        self.assertFalse(User.objects.filter(username="escalate").exists())
        self.client.force_login(self.admin)
        self.assertEqual(self.client.post(url, payload).status_code, 403)

    def test_customer_deduplicates_and_preserves_history(self):
        second = GuestRequest.objects.create(service="table", name="То же имя", phone="8 900 000 00 01", status="completed")
        self.assertEqual(second.customer_id, self.item.customer_id)
        self.assertEqual(Customer.objects.count(), 1)
        self.client.force_login(self.admin)
        customer = self.item.customer
        self.assertContains(self.client.get(reverse("customer_list")), "То же имя")
        detail = reverse("customer_detail", args=[customer.pk])
        self.assertContains(self.client.get(detail), "Секретный гость")
        r = self.client.post(detail, {"version": customer.updated_at.isoformat(), "favorite": "on", "note": "Столик у окна"})
        self.assertEqual(r.status_code, 302)
        customer.refresh_from_db()
        self.assertTrue(customer.favorite)
        self.assertEqual(customer.note, "Столик у окна")
        self.assertContains(self.client.get(reverse("customer_list")+"?filter=regular"), "То же имя")
        self.assertContains(self.client.get(reverse("customer_list")+"?q=89000000001"), "То же имя")

    def test_customer_orphan_cleanup_on_delete_and_phone_change(self):
        old = self.item.customer_id
        self.item.phone = "+79000000009"
        self.item.save(update_fields=["phone", "updated_at"])
        self.assertFalse(Customer.objects.filter(pk=old).exists())
        new = self.item.customer_id
        self.assertTrue(Customer.objects.filter(pk=new).exists())
        self.item.delete()
        self.assertFalse(Customer.objects.filter(pk=new).exists())
        walkin = GuestRequest.objects.create(service="table", name="Гость без брони", phone="", is_walkin=True)
        self.assertIsNone(walkin.customer_id)

    def public_booking(self, **overrides):
        payload = valid_payload(**overrides)
        response = self.client.post(reverse("create_public_request"), json.dumps(payload), content_type="application/json")
        self.assertEqual(response.status_code, 201)
        return response

    def test_public_cancel_releases_slot_and_notifies(self):
        self.client.logout()
        response = self.public_booking(service="table", phone="+79000000015")
        item = GuestRequest.objects.get(phone="+79000000015")
        item.table = self.table
        item.status = "confirmed"
        item.save()
        url = response.json()["status_url"]
        self.assertContains(self.client.get(url), "Отменить заявку")
        cancel_url = url + "cancel/"
        self.assertEqual(self.client.get(cancel_url).status_code, 405)
        self.assertEqual(self.client.post(cancel_url, {"confirm": "yes", "version": version_of(item)}).status_code, 302)
        item.refresh_from_db()
        self.assertEqual(item.status, "cancelled")
        self.assertEqual(BookingNotice.objects.filter(request=item).count(), 2)
        self.assertEqual(self.client.post(cancel_url, {"confirm": "yes", "version": version_of(item)}).status_code, 302)
        self.assertEqual(BookingNotice.objects.filter(request=item).count(), 2)
        self.assertContains(self.client.get(url), "Отменена")

    def test_guest_cancel_csrf_stale_and_live(self):
        response = self.public_booking(phone="+79000000016")
        item = GuestRequest.objects.get(phone="+79000000016")
        url = response.json()["status_url"]+"cancel/"
        csrf = Client(enforce_csrf_checks=True)
        self.assertEqual(csrf.post(url, {"confirm": "yes", "version": version_of(item)}).status_code, 403)
        self.assertEqual(self.client.post(url, {"confirm": "yes", "version": "old"}).status_code, 409)
        item.shift_state = "seated"
        item.save()
        self.assertEqual(self.client.post(url, {"confirm": "yes", "version": version_of(item)}).status_code, 409)
        self.assertEqual(self.client.post(url.replace("/cancel/", "x/cancel/"), {}).status_code, 404)

    def test_notifications_per_user_read_and_no_cache(self):
        self.public_booking(phone="+79000000017")
        notice = BookingNotice.objects.get(kind="new", request__phone="+79000000017")
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("notifications")), "Новая заявка")
        self.assertEqual(self.client.post(reverse("notice_read", args=[notice.pk])).status_code, 302)
        response = self.client.get(reverse("new_count"))
        self.assertEqual(response.json()["notices"], 0)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.client.force_login(self.chief)
        self.assertEqual(self.client.get(reverse("new_count")).json()["notices"], 1)
        self.assertEqual(self.client.post(reverse("notice_read_all")).status_code, 302)
        self.assertEqual(self.client.get(reverse("new_count")).json()["notices"], 0)
