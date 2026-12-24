"""Opt-in portion stock, price history and atomic bulk catalog operations."""
from decimal import Decimal
from django.contrib.auth.models import Permission
from django.db import IntegrityError, transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from operations import menu_operations as ops
from operations.menu_data import load_menu
from operations.models import MenuGroup, MenuItem, MenuItemEvent, MenuSection, StaffNotice
from operations.roles import ADMIN, BARTENDER, CHIEF, WAITER
from operations.tests import PLAIN_STATIC, make_user


@override_settings(STORAGES=PLAIN_STATIC)
class MenuOperationsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for name, role in (("chief", CHIEF), ("admin", ADMIN), ("bar", BARTENDER), ("waiter", WAITER)):
            setattr(cls, name, make_user("v43-" + name, role))
        cls.group = MenuGroup.objects.create(title="V43 group")
        cls.section = MenuSection.objects.create(group=cls.group,title="V43 section")
        cls.section2 = MenuSection.objects.create(group=cls.group,title="V43 move")
        cls.a = MenuItem.objects.create(section=cls.section,name="V43 dish A",price=Decimal("100"))
        cls.b = MenuItem.objects.create(section=cls.section,name="V43 dish B",price=Decimal("200"))

    def setUp(self):
        self.client.force_login(self.chief)

    def stock(self, item, action, **data):
        result = self.client.post(reverse("staff_menu_stock",args=[item.pk]),{
            "version":item.updated_at.isoformat(),"action":action,**data})
        item.refresh_from_db()
        return result

    def stop(self,item,state,**data):
        response = self.client.post(reverse("staff_menu_stop",args=[item.pk]),
            {"version":item.updated_at.isoformat(),"state":state,**data})
        item.refresh_from_db()
        return response

    def bulk(self, action, selected=None, **extra):
        if selected is None:
            selected=[f"{item.pk}|{item.updated_at.isoformat()}" for item in (self.a,self.b)]
        response=self.client.post(reverse("staff_menu_bulk"),
            {"action":action,"selection":selected,"confirm_bulk":"1",**extra})
        self.a.refresh_from_db()
        self.b.refresh_from_db()
        return response

    def edit(self, item, **updates):
        payload={"section":item.section_id,"name":item.name,"description":item.description,"weight":item.weight,
                 "price":str(item.price) if item.price is not None else "", "position":item.position,
                 "version":item.updated_at.isoformat(),"is_visible":"on"}
        if item.is_stopped:
            payload["is_stopped"]="on"
        response=self.client.post(reverse("staff_menu_edit",args=["item",item.pk]),payload|updates)
        item.refresh_from_db()
        return response

    def public_row(self, item):
        return next(x for group in load_menu()["menus"] for sec in group["sections"] for x in sec["items"] if x["name"]==item.name)

    def events(self,item,kind=None):
        qs=MenuItemEvent.objects.filter(item_ref=item.pk).order_by("pk")
        return qs.filter(kind=kind) if kind else qs

    def test_existing_catalog_untracked_and_public_compatibility(self):
        self.assertEqual(MenuItem.objects.exclude(pk__in=[self.a.pk,self.b.pk]).count(),94)
        self.assertEqual(MenuItem.objects.filter(stock_quantity__isnull=False).count(),0)
        self.assertEqual(self.a.stock_state,"untracked")
        self.assertFalse(self.public_row(self.a)["stopped"])
        self.assertNotIn("stock_quantity",self.public_row(self.a))
        self.assertEqual(MenuItemEvent.objects.count(),0)

    def test_enable_zero_restock_and_manual_stop_independent(self):
        self.assertEqual(self.stock(self.a,"enable",quantity=0,threshold=3).status_code,302)
        self.assertEqual(self.a.stock_state,"empty")
        self.assertTrue(self.a.effective_stopped)
        self.assertFalse(self.a.is_stopped)
        self.assertTrue(self.public_row(self.a)["stopped"])
        self.assertContains(self.client.get(reverse("menu")),"Временно нет в наличии")
        self.stop(self.a,"stop")
        self.stop(self.a,"resume")
        self.assertTrue(self.a.is_stopped)
        self.assertEqual(self.stock(self.a,"receive",quantity=2).status_code,302)
        self.assertTrue(self.a.effective_stopped)
        self.assertEqual(self.a.stock_state,"low")
        self.stop(self.a,"resume")
        self.assertFalse(self.public_row(self.a)["stopped"])
        self.assertEqual(list(self.events(self.a,"stock").values_list("action",flat=True)),["enable","receive"])
        self.assertEqual(list(self.events(self.a,"stop").values_list("action",flat=True)),["stop","resume"])

    def test_stock_movements_threshold_count_and_disable(self):
        self.stock(self.a,"enable",quantity=8,threshold=2)
        self.stock(self.a,"consume",quantity=6)
        self.assertEqual(self.a.stock_state,"low")
        self.assertEqual(self.a.stock_quantity,2)
        self.stock(self.a,"threshold",threshold=1)
        self.assertEqual(self.a.stock_state,"ok")
        self.stock(self.a,"count",quantity=2)  # same count is an actual count operation
        self.stock(self.a,"count",quantity=0)
        self.assertEqual(self.a.stock_state,"empty")
        self.assertEqual(self.stock(self.a,"disable").status_code,400)
        self.assertEqual(self.stock(self.a,"disable",confirm_disable="1").status_code,302)
        self.assertEqual((self.a.stock_quantity,self.a.stock_threshold),(None,None))
        self.assertFalse(self.a.effective_stopped)
        events=list(self.events(self.a,"stock"))
        self.assertEqual([e.action for e in events],["enable","consume","threshold","count","count","disable"])
        self.assertEqual(events[1].before_value,Decimal(8))
        self.assertEqual(events[1].after_value,Decimal(2))
        self.assertEqual(events[2].details,{"threshold_before":2,"threshold_after":1})
        self.assertContains(self.client.get(reverse("staff_menu_stock",args=[self.a.pk])),"История остатков")

    def test_stock_rejects_negative_overflow_invalid_and_untracked(self):
        self.assertEqual(self.stock(self.a,"receive",quantity=1).status_code,400)
        self.assertEqual(self.stock(self.a,"enable",quantity=-1,threshold=1).status_code,400)
        self.assertEqual(self.stock(self.a,"enable",quantity=1,threshold=1000001).status_code,400)
        self.stock(self.a,"enable",quantity=5,threshold=0)
        version=self.a.updated_at
        for action,value in (("receive",0),("receive",1000000),("consume",6),("count","1.5"),("count","not a number")):
            self.assertEqual(self.stock(self.a,action,quantity=value).status_code,400)
        self.assertEqual(self.a.stock_quantity,5)
        self.assertEqual(self.a.updated_at,version)
        self.assertEqual(self.events(self.a).count(),1)

    def test_stock_constraint_database(self):
        for fields in ({"stock_quantity":5}, {"stock_threshold":1}, {"stock_quantity":0,"stock_threshold":1000001},
                       {"stock_quantity":-1,"stock_threshold":1}):
            with self.assertRaises(IntegrityError),transaction.atomic():
                MenuItem.objects.filter(pk=self.a.pk).update(**fields)
        self.a.refresh_from_db()
        self.assertIsNone(self.a.stock_quantity)

    def test_stale_stock_version_does_not_double_count(self):
        self.stock(self.a,"enable",quantity=3,threshold=2)
        stale=self.a.updated_at.isoformat()
        self.stock(self.a,"receive",quantity=5)
        response=self.stock(self.a,"receive",quantity=5,version=stale)
        self.assertEqual(response.status_code,409)
        self.assertEqual(self.a.stock_quantity,8)
        self.assertEqual(self.events(self.a,"stock").count(),2)

    def test_four_roles_stock_permissions_and_read_only_waiter(self):
        url=reverse("staff_menu_stock",args=[self.a.pk])
        self.client.force_login(self.admin)
        self.assertEqual(self.stock(self.a,"enable",quantity=5,threshold=2).status_code,302)
        self.client.force_login(self.bar)
        self.assertEqual(self.client.get(url).status_code,200)
        self.assertEqual(self.stock(self.a,"receive",quantity=1).status_code,302)
        self.assertEqual(self.stock(self.a,"threshold",threshold=3).status_code,403)
        self.assertEqual(self.stock(self.a,"disable",confirm_disable="1").status_code,403)
        self.client.force_login(self.waiter)
        self.assertEqual(self.client.get(url).status_code,403)
        self.assertEqual(self.stock(self.a,"consume",quantity=1).status_code,403)
        r=self.client.get(reverse("staff_menu"),{"q":"V43 dish A"})
        self.assertNotContains(r,"6 порц.")
        self.assertNotContains(r,reverse("staff_menu_stock",args=[self.a.pk]))
        self.waiter.user_permissions.add(Permission.objects.get(content_type__app_label="operations",codename="manage_menu_stock"))
        self.client.force_login(self.waiter)
        self.assertEqual(self.client.get(url).status_code,403)
        self.assertEqual(self.bulk("stop").status_code,403)
        self.assertEqual(self.a.stock_quantity,6)

    def test_bulk_stop_resume_and_return_security(self):
        self.client.force_login(self.bar)
        r=self.bulk("stop",return_to="//evil.example/")
        self.assertEqual(r.url,reverse("staff_menu"))
        self.assertTrue(self.a.is_stopped and self.b.is_stopped)
        self.assertEqual(MenuItemEvent.objects.filter(kind="stop").count(),2)
        r=self.bulk("resume",return_to=reverse("workspace")+"?menu_status=stopped")
        self.assertEqual(r.url,reverse("workspace")+"?menu_status=stopped")
        self.assertFalse(self.a.is_stopped or self.b.is_stopped)
        self.assertEqual(MenuItemEvent.objects.filter(kind="stop").count(),4)

    def test_bulk_stale_and_zero_are_all_or_nothing(self):
        self.bulk("stop")
        old=f"{self.a.pk}|{self.a.updated_at.isoformat()}"
        self.stock(self.a,"enable",quantity=0,threshold=2)
        self.bulk("resume",selected=[old,f"{self.b.pk}|{self.b.updated_at.isoformat()}"])
        self.assertTrue(self.a.is_stopped and self.b.is_stopped)
        self.bulk("resume")  # current versions, zero balance still blocks all
        self.assertTrue(self.a.is_stopped and self.b.is_stopped)
        self.assertEqual(MenuItemEvent.objects.filter(kind="stop").count(),2)
        self.stock(self.a,"receive",quantity=1)
        self.bulk("resume")
        self.assertFalse(self.a.is_stopped or self.b.is_stopped)

    def test_bulk_invalid_or_unconfirmed_never_changes(self):
        token=f"{self.a.pk}|{self.a.updated_at.isoformat()}"
        self.bulk("stop",selected=[token,token])
        self.bulk("stop",selected=[token,"998877|2026-01-01"])
        self.bulk("stop",selected=[token,"bad"])
        self.bulk("stop",confirm_bulk="")
        self.bulk("stop",selected=[token]*51)
        self.assertFalse(self.a.is_stopped or self.b.is_stopped)
        self.assertEqual(MenuItemEvent.objects.count(),0)

    def test_bulk_visibility_move_chief_only_and_parent_hidden(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.bulk("hide").status_code,403)
        self.assertEqual(self.bulk("move",target_section=self.section2.pk).status_code,403)
        self.client.force_login(self.chief)
        self.bulk("hide")
        self.assertFalse(self.a.is_visible or self.b.is_visible)
        self.bulk("move",target_section=self.section2.pk)
        self.assertEqual(self.a.section_id,self.section2.pk)
        self.assertEqual(self.b.section_id,self.section2.pk)
        self.section2.is_visible=False
        self.section2.save()
        self.bulk("show")
        self.assertTrue(self.a.is_visible and self.b.is_visible)
        self.assertFalse(self.a.published)
        self.assertNotContains(self.client.get(reverse("menu")),self.a.name)
        self.assertEqual(MenuItemEvent.objects.filter(kind="visibility").count(),4)
        self.assertEqual(MenuItemEvent.objects.filter(kind="category").count(),2)

    def test_price_history_change_clear_noop_and_delete(self):
        self.assertEqual(self.edit(self.a,price="112.50").status_code,302)
        self.edit(self.a,price="112.50",description="new desc")
        self.edit(self.a,price="")
        self.assertEqual(list(self.events(self.a,"price").values_list("before_value","after_value")),
                         [(Decimal("100"),Decimal("112.50")),(Decimal("112.50"),None)])
        pk=self.a.pk
        self.client.post(reverse("staff_menu_delete",args=["item",pk]),{"version":self.a.updated_at.isoformat()})
        self.assertFalse(MenuItem.objects.filter(pk=pk).exists())
        self.assertEqual(MenuItemEvent.objects.filter(item_ref=pk,item__isnull=True,kind="price").count(),2)
        self.assertContains(self.client.get(reverse("staff_menu_report"),{"kind":"price","item":pk}),"удалённая позиция")

    def test_edit_cannot_clear_manual_stop_at_zero_or_mutate_stock(self):
        self.stock(self.a,"enable",quantity=0,threshold=2)
        self.stop(self.a,"stop")
        self.assertEqual(self.edit(self.a,is_stopped="",stock_quantity="999").status_code,400)
        self.assertTrue(self.a.is_stopped)
        self.assertEqual(self.a.stock_quantity,0)
        self.assertEqual(self.edit(self.a,stock_quantity="999",stock_threshold="123",price="150").status_code,302)
        self.assertEqual((self.a.stock_quantity,self.a.stock_threshold),(0,2))

    def test_availability_grouped_no_double_count_and_hidden(self):
        self.stock(self.a,"enable",quantity=0,threshold=2)
        self.stop(self.a,"stop")
        self.stock(self.b,"enable",quantity=1,threshold=2)
        c=MenuItem.objects.create(section=self.section,name="V43 untracked")
        d=MenuItem.objects.create(section=self.section,name="V43 hidden",is_visible=False,stock_quantity=0,stock_threshold=1)
        e=MenuItem.objects.create(section=self.section,name="V43 manual",is_stopped=True)
        f=MenuItem.objects.create(section=self.section,name="V43 zero",stock_quantity=0,stock_threshold=0)
        with self.assertNumQueries(1):
            row=next(x for x in ops.availability_counts() if x["section_id"]==self.section.pk)
        expected={"total":6,"available":2,"stopped":3,"hidden":1,"manual_only":1,"empty_only":1,"both":1,"low":1,"untracked":2,"tracked":3}
        for key,value in expected.items():
            self.assertEqual(row[key],value,key)
        report=self.client.get(reverse("staff_menu_report"))
        self.assertEqual(report.status_code,200)
        self.assertContains(report,"Причины недоступности")
        self.assertEqual(report.context["summary"]["both"],1)
        self.assertContains(self.client.get(reverse("staff_menu"),{"status":"low"}),self.b.name)
        self.assertNotContains(self.client.get(reverse("staff_menu"),{"status":"low"}),self.a.name)
        self.client.force_login(self.bar)
        self.assertEqual(self.client.get(reverse("staff_menu_report")).status_code,403)
        self.assertContains(self.client.get(reverse("workspace"),{"menu_status":"stopped","q":"V43"}),self.a.name)

    def test_csrf_and_http_methods(self):
        client=Client(enforce_csrf_checks=True)
        client.force_login(self.chief)
        stock=reverse("staff_menu_stock",args=[self.a.pk])
        self.assertEqual(client.post(stock,{"action":"enable","quantity":1,"threshold":0}).status_code,403)
        bulk=reverse("staff_menu_bulk")
        self.assertEqual(client.get(bulk).status_code,405)
        self.assertEqual(client.post(bulk,{"action":"stop"}).status_code,403)
        self.assertEqual(client.get(stock).status_code,200)
        self.assertEqual(client.post(stock,{"version":self.a.updated_at.isoformat(),"action":"enable","quantity":1,"threshold":0,
            "csrfmiddlewaretoken":client.cookies["csrftoken"].value}).status_code,302)

    def test_low_notifications_on_transitions_only_and_recipient_scope(self):
        self.stock(self.a,"enable",quantity=5,threshold=2)
        self.assertEqual(StaffNotice.objects.count(),0)
        self.stock(self.a,"consume",quantity=3)
        self.assertEqual(set(StaffNotice.objects.values_list("recipient_id",flat=True)),{self.chief.pk,self.admin.pk,self.bar.pk})
        self.assertEqual(StaffNotice.objects.count(),3)
        self.stock(self.a,"consume",quantity=1)
        self.stock(self.a,"count",quantity=1)
        self.assertEqual(StaffNotice.objects.count(),3)
        self.stock(self.a,"consume",quantity=1)
        self.assertEqual(StaffNotice.objects.count(),6)
        self.stock(self.a,"receive",quantity=1)
        self.assertEqual(StaffNotice.objects.count(),6)
        self.stock(self.a,"receive",quantity=5)
        self.stock(self.a,"consume",quantity=5)
        self.assertEqual(StaffNotice.objects.count(),9)
        self.b.is_visible=False
        self.b.save()
        self.stock(self.b,"enable",quantity=0,threshold=2)
        self.assertEqual(StaffNotice.objects.count(),9)
        self.client.force_login(self.waiter)
        self.assertNotContains(self.client.get(reverse("personal_notices")),"малый остаток")
        self.client.force_login(self.bar)
        self.assertContains(self.client.get(reverse("personal_notices")),"малый остаток")


from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from django.db import connection, connections
from django.test import TransactionTestCase


@override_settings(STORAGES=PLAIN_STATIC)
class ConcurrentStockTests(TransactionTestCase):
    def test_two_stock_writes_same_version_only_one_wins(self):
        if connection.vendor=="sqlite" and connection.creation.is_in_memory_db(connection.settings_dict["NAME"]):
            self.skipTest("Use file-backed SQLite with MULLER_TEST_DB")
        one,two=make_user("stock-v43-a",ADMIN),make_user("stock-v43-b",BARTENDER)
        section=MenuSection.objects.create(group=MenuGroup.objects.create(title="Concurrency"),title="Section")
        item=MenuItem.objects.create(section=section,name="Portion race",stock_quantity=4,stock_threshold=2)
        clients=[Client(),Client()]
        for client,user in zip(clients,(one,two)):
            client.force_login(user)
        version=item.updated_at.isoformat()
        barrier=Barrier(2)
        def run(index):
            try:
                barrier.wait(timeout=10)
                return clients[index].post(reverse("staff_menu_stock",args=[item.pk]),{
                    "version":version,"action":"consume","quantity":3}).status_code
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            result=list(pool.map(run,(0,1)))
        self.assertEqual(sorted(result),[302,409])
        item.refresh_from_db()
        self.assertEqual(item.stock_quantity,1)
        self.assertEqual(MenuItemEvent.objects.filter(item_ref=item.pk,kind="stock").count(),1)
        self.assertEqual(StaffNotice.objects.count(),2)
