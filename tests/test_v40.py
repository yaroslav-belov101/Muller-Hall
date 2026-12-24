"""Staff planning, time intervals, scope, handover and role changes."""
from datetime import datetime, time, timedelta
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.db import connection, connections
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from operations.models import (ChangeLog, GuestRequest, HallTable, PlannedShift, StaffNotice,
                               StaffShift, ShiftTable)
from operations.roles import ADMIN, BARTENDER, CHIEF, WAITER
from operations.staff_planning import time_report, monday
from operations.staff_views import version
from operations.tests import PLAIN_STATIC, make_user
from operations.booking import business_date

User = get_user_model()


@override_settings(STORAGES=PLAIN_STATIC, REQUEST_NOTIFICATION_EMAIL="", GUEST_MAIL_ENABLED=False)
class StaffPlanningTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for name, role in (("chief40", CHIEF), ("manager40", ADMIN), ("otheradmin40", ADMIN),
                           ("waiter40", WAITER), ("otherwaiter40", WAITER), ("bar40", BARTENDER)):
            setattr(cls, name[:-2], make_user(name, role))
        cls.no_role = User.objects.create_user(username="no-role40", is_staff=True)
        cls.root = User.objects.create_superuser(username="root40", password="root-only-pass")
        cls.table, cls.other, cls.free = list(HallTable.objects.filter(is_active=True, kind="table")[:3])

    def setUp(self):
        self.now = timezone.now()
        tomorrow = timezone.localdate() + timedelta(days=2)
        self.start = timezone.make_aware(datetime.combine(tomorrow, time(18)))
        self.end = self.start + timedelta(hours=8)

    def form(self, employee=None, start=None, end=None, **extra):
        return {"employee": (employee or self.waiter).pk,
                "starts_at": timezone.localtime(start or self.start).strftime("%Y-%m-%dT%H:%M"),
                "ends_at": timezone.localtime(end or self.end).strftime("%Y-%m-%dT%H:%M"), **extra}

    def plan(self, employee=None, start=None, end=None, **extra):
        return PlannedShift.objects.create(employee=employee or self.waiter,
            position=WAITER if employee is None or employee == self.waiter or employee == self.otherwaiter else BARTENDER,
            starts_at=start or self.start, ends_at=end or self.end, **extra)

    def test_create_night_plan_not_actual_shift_and_notice(self):
        self.client.force_login(self.manager)
        response = self.client.post(reverse("staff_plan_add"), self.form())
        self.assertEqual(response.status_code, 302)
        item = PlannedShift.objects.get()
        self.assertEqual((item.starts_at, item.ends_at), (self.start, self.end))
        self.assertEqual(item.position, WAITER)
        self.assertFalse(StaffShift.objects.exists())
        self.assertEqual(StaffNotice.objects.get().recipient, self.waiter)
        self.assertIn("плановая смена", StaffNotice.objects.get().message)
        self.assertTrue(ChangeLog.objects.filter(summary__contains="плановая смена").exists())
        self.assertContains(self.client.get(response.url), 'data-plan="%s"' % item.pk)

    def test_overlap_rejected_adjacent_allowed_and_cancelled_ignored(self):
        self.client.force_login(self.manager)
        plan = self.plan()
        url = reverse("staff_plan_add")
        response = self.client.post(url, self.form(start=self.start + timedelta(hours=1)))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(PlannedShift.objects.count(), 1)
        self.assertFalse(StaffNotice.objects.exists())
        response = self.client.post(url, self.form(start=self.end, end=self.end+timedelta(hours=1)))
        self.assertEqual(response.status_code, 302)
        plan.cancelled_at = self.now
        plan.save(update_fields=["cancelled_at"])
        self.assertEqual(self.client.post(url, self.form()).status_code, 302)
        self.assertEqual(PlannedShift.objects.count(), 3)

    def test_edit_stale_revision_and_idempotent_noop(self):
        self.client.force_login(self.manager)
        plan = self.plan()
        url = reverse("staff_plan_edit", args=[plan.pk])
        response = self.client.post(url, self.form(revision=1))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(StaffNotice.objects.exists())
        response = self.client.post(url, self.form(revision=1, end=self.end+timedelta(hours=1)))
        self.assertEqual(response.status_code, 302)
        plan.refresh_from_db()
        self.assertEqual(plan.revision, 2)
        response = self.client.post(url, self.form(revision=1, end=self.end+timedelta(hours=2)))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(StaffNotice.objects.count(), 1)

    def test_cancel_is_versioned_idempotent_and_preserves_record(self):
        plan = self.plan()
        self.client.force_login(self.chief)
        url = reverse("staff_plan_cancel", args=[plan.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.post(url, {"revision": 999})
        plan.refresh_from_db()
        self.assertIsNone(plan.cancelled_at)
        self.assertFalse(StaffNotice.objects.exists())
        self.client.post(url, {"revision": 1})
        self.client.post(url, {"revision": 1})
        plan.refresh_from_db()
        self.assertIsNotNone(plan.cancelled_at)
        self.assertEqual(plan.revision, 2)
        self.assertEqual(StaffNotice.objects.count(), 1)
        page = self.client.get(reverse("staff_schedule"), {"week": self.start.date().isoformat()})
        self.assertNotContains(page, f'data-plan="{plan.pk}"')
        page = self.client.get(reverse("staff_schedule"), {"week": self.start.date().isoformat(), "cancelled": "1"})
        self.assertContains(page, f'data-plan="{plan.pk}"')

    def test_started_plan_cannot_be_cancelled_or_changed(self):
        plan = self.plan(start=self.now-timedelta(hours=1), end=self.now+timedelta(hours=1))
        self.client.force_login(self.chief)
        self.client.post(reverse("staff_plan_cancel", args=[plan.pk]), {"revision": 1})
        self.client.post(reverse("staff_plan_edit", args=[plan.pk]), self.form(revision=1))
        plan.refresh_from_db()
        self.assertIsNone(plan.cancelled_at)
        self.assertEqual(plan.revision, 1)
        self.assertFalse(StaffNotice.objects.exists())

    def test_scope_and_write_permissions_all_roles(self):
        my = self.plan()
        foreign = self.plan(self.otherwaiter)
        admin_plan = PlannedShift.objects.create(employee=self.otheradmin, position=ADMIN,
            starts_at=self.start, ends_at=self.end)
        for person in (self.waiter, self.bar):
            self.client.force_login(person)
            self.assertEqual(self.client.get(reverse("staff_plan_add")).status_code, 403)
            self.assertEqual(self.client.post(reverse("staff_plan_cancel", args=[foreign.pk]), {"revision":1}).status_code, 403)
            site = self.client.get(reverse("staff_schedule"), {"week": self.start.date().isoformat()})
            self.assertNotContains(site, f'data-plan="{foreign.pk}"')
            self.assertNotContains(site, f'data-plan="{admin_plan.pk}"')
            if person == self.waiter:
                self.assertContains(site, f'data-plan="{my.pk}"')
            self.assertEqual(self.client.get(reverse("staff_time_report"), {"employee": self.otherwaiter.pk}).status_code, 403)
        self.client.force_login(self.manager)
        self.assertNotContains(self.client.get(reverse("staff_schedule"), {"week": self.start.date().isoformat()}), f'data-plan="{admin_plan.pk}"')
        self.assertEqual(self.client.get(reverse("staff_plan_edit", args=[admin_plan.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("staff_plan_add"), self.form(self.root)).status_code, 200)
        self.assertEqual(PlannedShift.objects.count(), 3)
        self.client.force_login(self.no_role)
        self.assertEqual(self.client.get(reverse("staff_schedule")).status_code, 403)
        self.assertEqual(self.client.get(reverse("staff_time_report")).status_code, 403)

    def test_invalid_times_csrf_and_week(self):
        self.client.force_login(self.manager)
        url = reverse("staff_plan_add")
        for payload in (self.form(end=self.start), self.form(end=self.start+timedelta(hours=25)),
                        self.form(start=self.now-timedelta(days=1)), self.form(start=self.now+timedelta(days=400), end=self.now+timedelta(days=400,hours=6))):
            self.assertEqual(self.client.post(url, payload).status_code, 200)
        self.assertFalse(PlannedShift.objects.exists())
        self.assertEqual(self.client.get(reverse("staff_schedule"), {"week": "bad"}).status_code, 400)
        self.assertEqual(self.client.get(reverse("staff_time_report"), {"date_from":"2030-01-01","date_to":"2030-02-01"}).status_code,400)
        secure = Client(enforce_csrf_checks=True)
        secure.force_login(self.manager)
        self.assertEqual(secure.post(url, self.form()).status_code,403)

    def test_week_spill_and_personal_summary(self):
        start = timezone.make_aware(datetime.combine(monday(self.start.date())+timedelta(days=7), time(0)))
        plan = self.plan(start=start-timedelta(hours=3), end=start+timedelta(hours=3))
        self.client.force_login(self.waiter)
        response = self.client.get(reverse("staff_schedule"), {"week": start.date().isoformat()})
        self.assertContains(response, f'data-plan="{plan.pk}"')
        self.assertEqual(response.context["days"][0]["plans"][0].pk,plan.pk)
        response = self.client.get(reverse("workspace"))
        self.assertEqual(response.context["personal_plan"].pk,plan.pk)

    def test_role_change_cancels_only_future_plans(self):
        future = self.plan()
        past = self.plan(start=self.now-timedelta(days=1), end=self.now-timedelta(hours=1))
        self.client.force_login(self.chief)
        response = self.client.post(reverse("employee_edit", args=[self.waiter.pk]), {
            "username":self.waiter.username,"first_name":"","last_name":"","role":BARTENDER,
            "active":"on","version":version(self.waiter)})
        self.assertEqual(response.status_code,302)
        future.refresh_from_db(); past.refresh_from_db()
        self.assertIsNotNone(future.cancelled_at)
        self.assertIsNone(past.cancelled_at)
        self.assertEqual(future.revision,2)

    def test_time_report_clips_night_and_overlaps_and_separates_open(self):
        day = timezone.localdate()-timedelta(days=2)
        base = timezone.make_aware(datetime.combine(day,time.min))
        def actual(left,right):
            record=StaffShift.objects.create(employee=self.waiter,ended_at=right)
            StaffShift.objects.filter(pk=record.pk).update(started_at=left)
        actual(base-timedelta(hours=3),base+timedelta(hours=3))
        actual(base+timedelta(hours=2),base+timedelta(hours=5))
        actual(base+timedelta(hours=4),None)
        self.plan(start=base-timedelta(hours=2),end=base+timedelta(hours=4))
        self.plan(start=base+timedelta(hours=5),end=base+timedelta(hours=8),cancelled_at=self.now)
        rows, totals = time_report([self.waiter],day,day,base+timedelta(hours=8))
        self.assertEqual(totals["planned_seconds"],4*3600)
        self.assertEqual(totals["closed_seconds"],5*3600)
        self.assertEqual(totals["open_seconds"],3*3600)
        self.assertEqual(rows[0]["open"],"3 ч 00 мин")
        self.client.force_login(self.waiter)
        page = self.client.get(reverse("staff_time_report"),{"date_from":day.isoformat(),"date_to":day.isoformat()})
        self.assertEqual(page.status_code,200)
        self.assertContains(page,"Закрытые смены")
        self.assertNotContains(page,self.otherwaiter.username)

    def test_selected_transfer_is_atomic_and_workload_deduplicated(self):
        source=StaffShift.objects.create(employee=self.waiter)
        target=StaffShift.objects.create(employee=self.otherwaiter)
        a=ShiftTable.objects.create(shift=source,table=self.table)
        b=ShiftTable.objects.create(shift=source,table=self.other)
        item=GuestRequest.objects.create(name="Private40",phone="+79000000000",service="table",
            visit_date=business_date(),visit_time=time(17),guests=3,table=self.table,status="confirmed",shift_state="seated")
        item.extra_tables.add(self.other)
        self.client.force_login(self.manager)
        page=self.client.get(reverse("workspace"))
        row=next(s for s in page.context["shifts"] if s.pk==source.pk)
        self.assertEqual(row.load["bookings"],1)
        self.assertEqual(row.load["guests"],3)
        self.assertEqual(row.load["occupied"],2)
        url=reverse("workspace")
        fake={"action":"transfer_selected","shift":target.pk,"source_shift":source.pk,"assignment":[a.pk,999999]}
        self.client.post(url,fake)
        self.assertEqual(ShiftTable.objects.filter(shift=source,active=True).count(),2)
        self.client.post(url,{**fake,"assignment":[a.pk]})
        self.assertEqual(ShiftTable.objects.filter(shift=source,active=True).count(),1)
        self.assertEqual(ShiftTable.objects.filter(shift=target,active=True).count(),1)
        a.refresh_from_db(); b.refresh_from_db()
        self.assertFalse(a.active); self.assertTrue(b.active)
        page=self.client.get(url)
        for s in page.context["shifts"]:
            self.assertEqual(s.load["split"],1)
            self.assertEqual(s.load["guests"],0)

    def test_employee_filters_and_protected_account(self):
        self.client.force_login(self.chief)
        plan = self.plan()
        StaffShift.objects.create(employee=self.waiter)
        page=self.client.get(reverse("employees"),{"role":WAITER,"state":"on_shift","q":"waiter40"})
        self.assertEqual([u.pk for u in page.context["employees"]],[self.waiter.pk])
        self.assertEqual(page.context["employees"][0].next_plan.pk,plan.pk)
        self.assertEqual(self.client.get(reverse("staff_plan_edit", args=[
            PlannedShift.objects.create(employee=self.root,position=CHIEF,starts_at=self.start,ends_at=self.end).pk])).status_code,403)


@override_settings(STORAGES=PLAIN_STATIC, REQUEST_NOTIFICATION_EMAIL="", GUEST_MAIL_ENABLED=False)
class ConcurrentPlanningTests(TransactionTestCase):
    def test_two_managers_cannot_create_overlapping_plans(self):
        if connection.vendor=="sqlite" and connection.creation.is_in_memory_db(connection.settings_dict["NAME"]):
            self.skipTest("Use file-backed SQLite with MULLER_TEST_DB")
        one,two=make_user("plan1",ADMIN), make_user("plan2",ADMIN)
        waiter=make_user("plan3",WAITER)
        clients=[Client(),Client()]
        for c,user in zip(clients,[one,two]): c.force_login(user)
        day=timezone.localdate()+timedelta(days=2)
        values={"employee":waiter.pk,"starts_at":f"{day.isoformat()}T12:00","ends_at":f"{day.isoformat()}T21:00"}
        barrier=Barrier(2)
        def run(index):
            try:
                barrier.wait(timeout=10)
                return clients[index].post(reverse("staff_plan_add"),values).status_code
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            result=list(pool.map(run,(0,1)))
        self.assertEqual(sorted(result),[302,409])
        self.assertEqual(PlannedShift.objects.count(),1)
        self.assertEqual(StaffNotice.objects.count(),1)
