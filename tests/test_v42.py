"""CRM search, retained-history metrics, candidate review, preferences and privacy."""
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from operations.booking import business_date
from operations.crm_normalization import search_name, search_phone
from operations.crm_reports import filter_profiles, possible_duplicates, profiles, totals
from operations.models import ChangeLog, Customer, GuestRequest
from operations.roles import ADMIN, BARTENDER, CHIEF, WAITER
from operations.tests import PLAIN_STATIC, make_user


@override_settings(STORAGES=PLAIN_STATIC, REQUEST_NOTIFICATION_EMAIL="", GUEST_MAIL_ENABLED=False)
class CRMTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for name, role in (("admin", ADMIN), ("chief", CHIEF), ("waiter", WAITER), ("bar", BARTENDER)):
            setattr(cls, name, make_user("v42-" + name, role))
        cls.today = business_date()

    def setUp(self):
        self.client.force_login(self.admin)

    def visit(self, n=1, **fields):
        data = {"name": "Семён Иванов", "phone": f"+79001234{n:03}",
                "service": "table", "visit_date": self.today, "status": "new"}
        return GuestRequest.objects.create(**(data | fields))

    def ids(self, **filters):
        return set(filter_profiles(profiles(self.today), today=self.today, **filters).values_list("pk", flat=True))

    def test_normalization_and_partial_save(self):
        a = self.visit(name="  СЕМЁН\u00a0  Иванов ", phone="+７ ９００ １２３ ４００１")
        self.assertEqual(a.crm_name_search, "семен иванов")
        self.assertEqual(a.crm_phone_search, "79001234001")
        a.name = "Иван Петров"
        a.save(update_fields=["name"])
        a.refresh_from_db()
        self.assertEqual(a.crm_name_search, "иван петров")
        cid = a.customer_id
        a.status = "confirmed"
        a.save(update_fields=["status"])
        a.refresh_from_db()
        self.assertEqual(a.customer_id, cid)
        self.assertEqual(a.crm_name_search, "иван петров")
        a.phone = "+79001234009"
        a.save(update_fields=["phone"])
        a.refresh_from_db()
        self.assertFalse(Customer.objects.filter(pk=cid).exists())
        self.assertEqual(a.crm_phone_search, "79001234009")
        a.is_walkin = True
        a.save(update_fields=["is_walkin"])
        a.refresh_from_db()
        self.assertIsNone(a.customer_id)
        self.assertEqual((a.crm_name_search, a.crm_phone_search), ("", ""))

    def test_historical_name_search_and_phone_alias(self):
        a = self.visit(name="Семён Иванов")
        b = self.visit(name="Новое имя", phone="8 (900) 123-40-01")
        self.assertEqual(a.customer_id, b.customer_id)
        for q in ("СЕМЕН ИВАНОВ", "  семён    иванов ", "+79001234001", "9001234001", "1234001", "Иванов"):
            self.assertEqual(self.ids(query=q), {a.customer_id})
        self.assertEqual(self.ids(query="Иван 001"), set())
        other = self.visit(2, name="Семёнка")
        self.assertEqual(self.ids(query="СЕМЁН"), {a.customer_id, other.customer_id})

    def test_segments_and_boundary(self):
        a = self.visit(1, status="completed", visit_date=self.today-timedelta(days=90))
        self.visit(1, status="completed", visit_date=None, service="bowling")
        b = self.visit(2, status="completed", visit_date=self.today-timedelta(days=89))
        c = self.visit(3, status="completed", visit_date=self.today-timedelta(days=95))
        self.visit(3, visit_date=self.today+timedelta(days=1), status="confirmed")
        d = self.visit(4, status="cancelled", cancellation_reason="no_show")
        e = self.visit(5, status="completed", visit_date=None)
        self.assertEqual(self.ids(subset="inactive"), {a.customer_id})
        self.assertEqual(self.ids(subset="repeat"), {a.customer_id})
        self.assertEqual(self.ids(subset="first"), {b.customer_id,c.customer_id,e.customer_id})
        self.assertEqual(self.ids(subset="upcoming"), {c.customer_id})
        self.assertEqual(self.ids(subset="new"), {d.customer_id})
        self.assertEqual(self.ids(subset="no_show"), {d.customer_id})
        d.customer.favorite = True
        d.customer.save()
        self.assertEqual(self.ids(subset="regular"), {a.customer_id, d.customer_id})
        with self.assertNumQueries(1):
            counts = totals(profiles(self.today), self.today)
        self.assertEqual(counts, {"total":5, "repeat":1, "regular":2, "first":3, "new":1, "inactive":1, "upcoming":1, "favorite":1})

    def test_service_filter_preserves_profile_counts_and_order(self):
        a = self.visit(1, status="completed", service="bowling")
        self.visit(1, status="completed", service="table", visit_date=self.today-timedelta(days=2))
        b = self.visit(2, status="completed", service="table", visit_date=self.today-timedelta(days=10))
        c = self.visit(3, visit_date=None, status="completed")
        results = list(filter_profiles(profiles(self.today), today=self.today, service="bowling"))
        self.assertEqual([(r.pk, r.completed, r.total_visits) for r in results], [(a.customer_id, 2, 2)])
        oldest = list(filter_profiles(profiles(self.today), today=self.today, sort="oldest"))
        self.assertEqual([r.pk for r in oldest], [b.customer_id,a.customer_id,c.customer_id])

    def test_duplicate_candidates_from_historical_names_not_merge(self):
        a = self.visit(1, name="Семён Иванов")
        self.visit(1, name="Другое имя")
        b = self.visit(2, name="СЕМЕН    ИВАНОВ")
        c = self.visit(3, name="Семён")
        d = self.visit(4, name="Семён")
        self.visit(5, name="Семён Иванов", is_walkin=True)
        self.assertEqual(self.ids(subset="duplicates"), {a.customer_id,b.customer_id})
        self.assertEqual([r.pk for r in possible_duplicates(a.customer,self.today)], [b.customer_id])
        self.assertEqual(list(possible_duplicates(c.customer,self.today)), [])
        row = profiles(self.today).get(pk=a.customer_id)
        self.assertEqual(row.distinct_names, 2)
        r = self.client.get(reverse("customer_detail", args=[a.customer_id]))
        self.assertContains(r, "Возможные дубли")
        self.assertContains(r, reverse("customer_detail", args=[b.customer_id]))
        self.assertContains(r, "указаны разные имена")
        self.assertEqual(Customer.objects.count(), 4)
        self.assertEqual(GuestRequest.objects.get(pk=b.pk).customer_id,b.customer_id)

    def test_list_post_search_pagination_and_privacy_headers(self):
        for n in range(1, 28):
            self.visit(n, name="Особое Имя TEST42")
        route = reverse("customer_list")
        r = self.client.post(route, {"q":"Особое Имя TEST42","page":"2","sort":"visits"})
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.context["page"].paginator.count,27)
        self.assertEqual(len(r.context["page"].object_list),2)
        self.assertEqual(r["Referrer-Policy"],"strict-origin")
        self.assertIn("no-store",r["Cache-Control"])
        self.assertNotContains(r, "?q=")
        self.assertContains(r,'form="crm-search"')
        self.assertContains(r,'method="post"')

    def test_view_filters_history_and_metrics_independent(self):
        a = self.visit(1, status="completed", service="table")
        self.visit(1, status="cancelled", cancellation_reason="no_show", service="bowling")
        self.visit(1, status="completed", service="billiards")
        r = self.client.get(reverse("customer_detail",args=[a.customer_id]),{"service":"bowling","status":"cancelled"})
        self.assertEqual(len(r.context["page"].object_list),1)
        self.assertEqual(r.context["customer"].completed,2)
        self.assertEqual(r.context["customer"].no_show,1)
        self.assertEqual(sum(row["count"] for row in r.context["service_history"]),2)
        self.assertContains(r,"Неявка")
        self.assertEqual(r["Referrer-Policy"],"strict-origin")
        self.assertIn("no-store",r["Cache-Control"])

    def test_preferences_optimistic_lock_and_clear(self):
        a = self.visit()
        route = reverse("customer_detail",args=[a.customer_id])
        item = a.customer
        before = item.updated_at.isoformat()
        data = {"version":before,"favorite":"on","note":"PRIVATE_NOTE_42","preferred_seating":"window","preferred_service":"bowling"}
        self.assertEqual(self.client.post(route,data).status_code,302)
        item.refresh_from_db()
        self.assertEqual((item.preferred_seating,item.preferred_service),("window","bowling"))
        self.assertEqual(self.client.post(route,{**data,"note":"STALE"}).status_code,409)
        item.refresh_from_db()
        self.assertEqual(item.note,"PRIVATE_NOTE_42")
        self.assertEqual(self.client.post(route,{"action":"clear","version":item.updated_at.isoformat()}).status_code,400)
        self.assertEqual(self.client.post(route,{"action":"clear","version":before,"confirm_clear":"1"}).status_code,409)
        self.assertEqual(self.client.post(route,{"action":"clear","version":item.updated_at.isoformat(),"confirm_clear":"1"}).status_code,302)
        item.refresh_from_db()
        self.assertFalse(item.favorite)
        self.assertEqual((item.note,item.preferred_seating,item.preferred_service),("","",""))
        self.assertTrue(GuestRequest.objects.filter(pk=a.pk,customer=item).exists())
        self.assertFalse(ChangeLog.objects.filter(summary__contains="PRIVATE_NOTE_42").exists())
        self.assertFalse(any("PRIVATE_NOTE_42" in str(row) for row in ChangeLog.objects.values_list("changes",flat=True)))

    def test_invalid_preference_not_saved_and_xss_escaped(self):
        a = self.visit(name="<script>alert(42)</script>")
        item = a.customer
        url = reverse("customer_detail",args=[item.pk])
        r = self.client.post(url,{"version":item.updated_at.isoformat(),"preferred_seating":"invalid","note":"ignored"})
        self.assertEqual(r.status_code,200)
        self.assertFalse(Customer.objects.get(pk=item.pk).note)
        r = self.client.post(url,{"version":item.updated_at.isoformat(),"note":"<img src=x onerror=alert(42)>"} )
        self.assertEqual(r.status_code,302)
        r = self.client.get(url)
        self.assertNotContains(r,"<script>alert(42)</script>")
        self.assertNotContains(r,"<img src=x onerror=alert(42)>")
        self.assertContains(r,"&lt;img")

    def test_permissions_for_four_roles_anonymous_and_rogue_direct_perm(self):
        a = self.visit()
        routes = [reverse("customer_list"),reverse("customer_detail",args=[a.customer_id])]
        for user in (self.chief,self.admin,self.waiter,self.bar):
            self.client.force_login(user)
            for route in routes:
                self.assertEqual(self.client.get(route).status_code,200 if user in (self.chief,self.admin) else 403)
        self.waiter.user_permissions.add(Permission.objects.get(content_type__app_label="operations",codename="view_customer"))
        self.client.force_login(self.waiter)
        self.assertEqual(self.client.get(routes[0]).status_code,403)
        self.client.logout()
        self.assertEqual(self.client.get(routes[0]).status_code,302)

    def test_csrf_required_for_crm_search_and_clear(self):
        a = self.visit()
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        self.assertEqual(client.post(reverse("customer_list"),{"q":"name"}).status_code,403)
        self.assertEqual(client.post(reverse("customer_detail",args=[a.customer_id]),{"action":"clear"}).status_code,403)
        response = client.get(reverse("customer_list"))
        self.assertEqual(response.status_code,200)
        self.assertEqual(client.post(reverse("customer_list"),{"q":"семен","csrfmiddlewaretoken":client.cookies["csrftoken"].value}).status_code,200)

    def test_retention_orphan_and_derived_search_removed(self):
        a = self.visit(status="completed",visit_date=self.today-timedelta(days=120))
        GuestRequest.objects.filter(pk=a.pk).update(created_at=timezone.now()-timedelta(days=120))
        customer = a.customer
        customer.note = "PRIVATE_42_RETENTION"
        customer.preferred_seating = "quiet"
        customer.save()
        call_command("purge_requests",days=90,stdout=StringIO())
        self.assertFalse(GuestRequest.objects.filter(pk=a.pk).exists())
        self.assertFalse(Customer.objects.filter(pk=customer.pk).exists())
        self.assertEqual(self.ids(query="Семён Иванов"),set())

    def test_search_is_sql_paginated_not_materialized(self):
        for n in range(1,5):
            self.visit(n,name="Тестовое Имя")
        with self.assertNumQueries(1):
            result = list(filter_profiles(profiles(self.today),today=self.today,query="тЕсТОвоЕ",subset="duplicates")[:2])
        self.assertEqual(len(result),2)

    def test_export_is_aggregate_and_chief_only(self):
        a = self.visit(name="PRIVATE_NAME_42", phone="+79001112233")
        a.customer.note = "PRIVATE_NOTE_42_EXPORT"
        a.customer.save()
        url = reverse("customer_segments_export")
        for user in (self.admin,self.waiter,self.bar):
            self.client.force_login(user)
            self.assertEqual(self.client.get(url).status_code,403)
        self.client.force_login(self.chief)
        r = self.client.get(url)
        self.assertEqual(r.status_code,200)
        self.assertContains(r,"Всего карточек;1")
        self.assertContains(r,"Без завершённых посещений;1")
        for private in ("PRIVATE_NAME_42","79001112233","PRIVATE_NOTE_42_EXPORT",a.customer.key):
            self.assertNotContains(r,private)
        self.assertIn("no-store",r["Cache-Control"])
