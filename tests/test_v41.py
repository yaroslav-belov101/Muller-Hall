"""Management analytics, explicit no-show, privacy and monthly retention."""
from datetime import datetime, date, time, timedelta
from io import StringIO
from unittest.mock import patch
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from operations.analytics import Period, occupancy_report, report_visits
from operations.booking import business_date
from operations.management_analytics import booking_comparison, build_management_report, parse_management, staffing_hours
from operations.models import (AnalyticsTracking, ArchivedRequestTotal, ChangeLog, GuestRequest,
                               HallOccupancy, HallTable, PlannedShift, StaffShift)
from operations.monthly_analytics import build_monthly_report, parse_month_period
from operations.request_common import version_of
from operations.roles import ADMIN, BARTENDER, CHIEF, WAITER
from operations.tests import PLAIN_STATIC, make_user
from operations.public_views import status_url


def moment(day,h,m=0):
    return timezone.make_aware(datetime.combine(day,time(h,m)))


@override_settings(STORAGES=PLAIN_STATIC, REQUEST_NOTIFICATION_EMAIL="", GUEST_MAIL_ENABLED=False)
class ManagementAnalyticsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for name,role in (("chief41",CHIEF),("admin41",ADMIN),("bar41",BARTENDER),("waiter41",WAITER)):
            setattr(cls,name[:-2],make_user(name,role))
        cls.table=HallTable.objects.create(label="V41 table",kind="table",seats=4)
        cls.zone=HallTable.objects.create(label="V41 zone",kind="zone")
        HallTable.objects.exclude(pk__in=[cls.table.pk,cls.zone.pk]).update(is_active=False)
        cls.day=date(2026,12,4)
        cls.now=moment(cls.day+timedelta(days=1),3)
        AnalyticsTracking.objects.filter(pk=1).update(started_at=moment(cls.day,12))

    def item(self,**fields):
        return GuestRequest.objects.create(**({"name":"PRIVATE_NAME_41","phone":"+79001112233","comment":"PRIVATE_COMMENT_41",
            "service":"table","visit_date":self.day,"visit_time":time(18),"guests":3,"duration_minutes":120,
            "status":"confirmed","table":self.table}|fields))

    def test_compare_equal_windows_one_grouped_query_and_service_filter(self):
        day=self.day
        self.item(status="completed")
        self.item(status="cancelled",cancellation_reason="no_show")
        self.item(status="cancelled")
        self.item(status="completed",is_walkin=True,guests=2)
        self.item(status="completed",service="bowling")
        self.item(visit_date=day-timedelta(days=1),status="completed")
        with self.assertNumQueries(1):
            report=booking_comparison(Period(day,day,"table"),"day")
        self.assertEqual(report["previous"].start,day-timedelta(days=1))
        self.assertEqual(report["current"]["bookings"],3)
        self.assertEqual(report["current"]["completed"],2)
        self.assertEqual(report["current"]["guests"],5)
        self.assertEqual(report["current"]["no_show"],1)
        self.assertEqual(report["current"]["unknown_cancel"],1)
        self.assertEqual(report["current"]["cancel_rate"],66.7)
        self.assertEqual(report["previous_values"]["completed"],1)
        self.assertEqual(report["comparison"][0]["relative"],200.0)
        self.assertEqual(report["comparison"][-1]["delta"],33.3)

    def test_zero_comparison_and_week_month_bucket_edges(self):
        period=Period(date(2026,11,29),date(2026,12,5))
        self.item(status="completed")
        for group,count in (("day",7),("week",2),("month",2)):
            r=booking_comparison(period,group)
            self.assertEqual(len(r["trend"]),count)
            self.assertEqual(sum(row["bookings"] for row in r["trend"]),1)
            self.assertEqual(r["trend"][0]["start"],period.start)
            self.assertEqual(r["trend"][-1]["end"],period.end)
            self.assertIsNone(r["comparison"][0]["relative"])
            self.assertIsNone(r["comparison"][-1]["delta"])
        with self.assertRaises(ValueError):
            parse_management({"group":"invalid"},self.now)

    def test_resource_type_capacity_and_joined_plan_overlap(self):
        first=self.item(visit_time=time(18))
        first.extra_tables.add(self.zone)
        self.item(visit_time=time(19),table=self.table)
        self.item(visit_time=time(18),status="cancelled")
        report=build_management_report(Period(self.day,self.day),"day",self.now)
        o=report["occupancy"]
        self.assertEqual(o["planned_hours"],5)
        self.assertEqual(o["capacity_hours"],28)
        groups={row["name"]:row for row in o["resource_groups"]}
        self.assertEqual(groups["Столы"]["planned"],3)
        self.assertEqual(groups["Зоны"]["planned"],2)
        self.assertEqual(report["trend"][0]["capacity"],28)
        self.assertEqual(report["trend"][0]["rate"],17.9)

    def test_deleted_actual_resource_unknown_type_and_no_fake_occupancy(self):
        item=self.item()
        row=HallOccupancy.objects.create(request=item,table=None,table_label="Former",
            business_day=self.day,service="table",started_at=moment(self.day,18),ended_at=moment(self.day,20))
        r=occupancy_report(Period(self.day,self.day),report_visits(Period(self.day,self.day)),self.now)
        group=next(x for x in r["resource_groups"] if x["name"]=="Неизвестный / прежний тип")
        self.assertEqual(group["actual"],2)
        self.assertIsNone(group["rate"])
        self.assertIsNone(next(x for x in r["tables"] if x["name"]=="Former")["capacity"])

    def test_staff_hourly_clips_business_day_and_merges_overlaps(self):
        # 04:00 boundary; a closed 02:00..06:00 overlaps 05:00..07:00.
        def shift(employee,start,end):
            s=StaffShift.objects.create(employee=employee,ended_at=end)
            StaffShift.objects.filter(pk=s.pk).update(started_at=start)
        shift(self.waiter,moment(self.day,2),moment(self.day,6))
        shift(self.waiter,moment(self.day,5),moment(self.day,7))
        shift(self.waiter,moment(self.day,6),None)
        shift(self.bar,moment(self.day,5),moment(self.day,6))
        PlannedShift.objects.create(employee=self.waiter,position=WAITER,starts_at=moment(self.day,3),ends_at=moment(self.day,6))
        PlannedShift.objects.create(employee=self.bar,position=BARTENDER,starts_at=moment(self.day,5),ends_at=moment(self.day,7),cancelled_at=self.now)
        now=moment(self.day,8)
        with self.assertNumQueries(2):
            r=staffing_hours(Period(self.day,self.day,"bowling"),now)
        self.assertEqual((r["planned"],r["closed"],r["open"]),(2,4,1))
        self.assertEqual(r["open_employees"],1)
        self.assertEqual(r["hourly"][1]["closed"],2) # 05:00-06:00 two employees
        self.assertEqual(r["hourly"][3]["open"],1) # 07:00-08:00 only extra open
        self.assertEqual(r["daily"][0]["planned"],2)

    def test_staff_night_hours_use_preceding_business_date(self):
        next_day=self.day+timedelta(days=1)
        s=StaffShift.objects.create(employee=self.waiter,ended_at=moment(next_day,2))
        StaffShift.objects.filter(pk=s.pk).update(started_at=moment(self.day,23))
        r=staffing_hours(Period(self.day,self.day),self.now)
        self.assertEqual(r["closed"],3)
        self.assertEqual(next(x for x in r["hourly"] if x["label"]=="00:00 +1")["closed"],1)
        self.assertEqual(next(x for x in r["hourly"] if x["label"]=="01:00 +1")["closed"],1)

    def test_manage_report_chief_only_csv_private_no_contact_and_archive_warning(self):
        self.item(status="cancelled",cancellation_reason="no_show")
        ArchivedRequestTotal.objects.create(month=self.day.replace(day=1),service="table",status="cancelled",requests=5)
        params={"date_from":str(self.day),"date_to":str(self.day),"group":"day"}
        for role in (self.admin,self.waiter,self.bar):
            role.user_permissions.add(Permission.objects.get(codename="view_analytics"))
            self.client.force_login(role)
            self.assertEqual(self.client.get(reverse("analytics_management"),params).status_code,403)
            self.assertEqual(self.client.get(reverse("analytics_management_export"),params).status_code,403)
        self.client.force_login(self.chief)
        page=self.client.get(reverse("analytics_management"),params)
        self.assertContains(page,"Сравнение периодов")
        self.assertContains(page,"Неявка")
        self.assertTrue(page.context["report"]["archive_overlap"])
        self.assertIn("no-store",page.headers["Cache-Control"])
        csv=self.client.get(reverse("analytics_management_export"),params)
        self.assertEqual(csv.status_code,200)
        for private in ("PRIVATE_NAME_41","+79001112233","PRIVATE_COMMENT_41"):
            self.assertNotContains(page,private)
            self.assertNotIn(private,csv.content.decode())
        self.assertIn("Отмеченные неявки",csv.content.decode())
        self.assertEqual(self.client.get(reverse("analytics_management"),{"group":"bad"}).status_code,400)

    def test_monthly_archive_preserves_dispositions_unknown_historical(self):
        self.item(status="cancelled",cancellation_reason="no_show")
        self.item(status="cancelled",cancellation_reason="guest")
        self.item(status="cancelled",cancellation_reason="staff")
        self.item(status="cancelled")
        ArchivedRequestTotal.objects.create(month=self.day.replace(day=1),service="table",status="cancelled",requests=2)
        GuestRequest.objects.all().update(created_at=moment(self.day,10))
        today=date(2027,3,1)
        p=parse_month_period({"month_from":"2026-12","month_to":"2026-12"},today)
        with self.assertNumQueries(1):
            before=build_monthly_report(p,today)
        self.assertEqual(before["cancellation_totals"],{"no_show":1,"guest_cancel":1,"staff_cancel":1,"unknown_cancel":3})
        with patch("django.utils.timezone.now",return_value=moment(today,12)):
            call_command("purge_requests",days=30,stdout=StringIO())
            call_command("purge_requests",days=30,stdout=StringIO())
        after=build_monthly_report(p,today)
        self.assertEqual(after["cancellation_totals"],before["cancellation_totals"])
        self.assertEqual(after["totals"]["cancelled"],6)
        self.assertEqual(after["totals"]["archived"],6)
        self.assertFalse(GuestRequest.objects.exists())

    def mark(self,item,**data):
        return self.client.post(reverse("mark_no_show",args=[item.pk]),{"version":version_of(item),"confirm":"yes",**data})

    def test_explicit_no_show_requires_correct_role_version_confirmation_and_grace(self):
        item=self.item()
        with patch("django.utils.timezone.now",return_value=moment(self.day,18,31)):
            self.client.force_login(self.waiter)
            self.assertEqual(self.mark(item).status_code,403)
            self.client.force_login(self.admin)
            self.assertEqual(self.client.get(reverse("mark_no_show",args=[item.pk])).status_code,405)
            self.mark(item,version="old")
            self.mark(item,confirm="")
            item.refresh_from_db()
            self.assertEqual(item.status,"confirmed")
        with patch("django.utils.timezone.now",return_value=moment(self.day,18,29)):
            self.mark(item)
            item.refresh_from_db()
            self.assertEqual(item.status,"confirmed")
        with patch("django.utils.timezone.now",return_value=moment(self.day,18,30)):
            self.assertEqual(self.mark(item).status_code,302)
            item.refresh_from_db()
            self.assertEqual((item.status,item.cancellation_reason),("cancelled","no_show"))
            self.mark(item)
            self.assertEqual(ChangeLog.objects.filter(request=item,summary__contains="неявка").count(),1)

    def test_no_show_checks_overnight_and_prior_actual_seating(self):
        late=self.item(visit_time=time(1))
        seated=self.item(shift_state="seated")
        previously=self.item()
        HallOccupancy.objects.create(request=previously,table=self.table,table_label=self.table.label,service="table",
            business_day=self.day,started_at=moment(self.day,18),ended_at=moment(self.day,19))
        pending=self.item(status="new")
        unscheduled=self.item(visit_time=None)
        walkin=self.item(is_walkin=True)
        self.client.force_login(self.admin)
        with patch("django.utils.timezone.now",return_value=moment(self.day,23)):
            for item in (late,seated,previously,pending,unscheduled,walkin):
                self.mark(item)
                item.refresh_from_db()
                self.assertNotEqual(item.cancellation_reason,"no_show")
        with patch("django.utils.timezone.now",return_value=moment(self.day+timedelta(days=1),1,30)):
            self.mark(late)
        late.refresh_from_db()
        self.assertEqual(late.cancellation_reason,"no_show")

    def test_staff_cancel_and_reopen_clear_previous_disposition(self):
        item=self.item(status="cancelled",cancellation_reason="no_show")
        self.client.force_login(self.admin)
        url=reverse("update_request_status",args=[item.pk])
        self.client.post(url,{"status":"confirmed","version":version_of(item)})
        item.refresh_from_db()
        self.assertEqual(item.status,"confirmed")
        self.assertEqual(item.cancellation_reason,"")
        self.client.post(url,{"status":"cancelled","version":version_of(item)})
        item.refresh_from_db()
        self.assertEqual(item.cancellation_reason,"staff")
        with self.assertRaises(IntegrityError),transaction.atomic():
            GuestRequest.objects.filter(pk=item.pk).update(status="completed")

    def test_public_cancel_classified_only_when_authorized(self):
        future=business_date()+timedelta(days=2)
        item=self.item(visit_date=future,consent_at=timezone.now())
        url=status_url(item)
        response=self.client.get(url)
        token=response.context["token"]
        cancel=reverse("public_request_cancel",args=[token])
        self.client.post(cancel,{"confirm":"yes","version":version_of(item)})
        item.refresh_from_db()
        self.assertEqual((item.status,item.cancellation_reason),("cancelled","guest"))
