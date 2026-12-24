"""Non-fiscal tickets: ownership, queue transitions, exact bill, stock and retention."""
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.db import IntegrityError, transaction, connection, connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from operations.booking import business_date
from operations.models import (GuestRequest, HallTable, StaffShift, ShiftTable, MenuGroup, MenuSection,
    MenuItem, MenuItemEvent, ServiceOrder, ServiceOrderLine, ServiceOrderEvent, StaffNotice)
from operations.roles import ADMIN, CHIEF, BARTENDER, WAITER
from operations.service_orders import bill_rows
from operations.tests import make_user, PLAIN_STATIC


@override_settings(STORAGES=PLAIN_STATIC, REQUEST_NOTIFICATION_EMAIL="", GUEST_MAIL_ENABLED=False)
class OrderTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for name,role in (("chief",CHIEF),("admin",ADMIN),("bar",BARTENDER),("waiter",WAITER),("other",WAITER)):
            setattr(cls,name,make_user("v44-"+name,role))
        cls.table=HallTable.objects.create(label="V44 A",kind="table",seats=4)
        cls.table2=HallTable.objects.create(label="V44 B",kind="table",seats=4)
        cls.visit=GuestRequest.objects.create(name="PRIVATE_NAME_44",phone="+79001112233",service="table",
            visit_date=business_date(),guests=3,status="confirmed",shift_state="seated",table=cls.table)
        cls.shift=StaffShift.objects.create(employee=cls.waiter)
        ShiftTable.objects.create(shift=cls.shift,table=cls.table)
        cls.other_shift=StaffShift.objects.create(employee=cls.other)
        ShiftTable.objects.create(shift=cls.other_shift,table=cls.table2)
        cls.cat=MenuSection.objects.create(group=MenuGroup.objects.create(title="V44 Group"),title="V44 Category")
        cls.dish=MenuItem.objects.create(section=cls.cat,name="V44 tracked",price=Decimal("10.01"),stock_quantity=5,stock_threshold=2)
        cls.drink=MenuItem.objects.create(section=cls.cat,name="V44 untracked",price=Decimal("1.15"))

    def setUp(self):
        self.client.force_login(self.waiter)

    def open(self,visit=None):
        visit=visit or self.visit
        r=self.client.post(reverse("visit_order",args=[visit.pk]))
        self.assertEqual(r.status_code,302,r.content[:800])
        return ServiceOrder.objects.get(visit=visit)

    def act(self,order,action,**kw):
        r=self.client.post(reverse("service_order_detail",args=[order.pk]),{"action":action,"revision":order.revision,**kw})
        order.refresh_from_db()
        return r

    def add(self,order,dish=None,quantity=1,guest_no=0):
        self.assertEqual(self.act(order,"add",item=(dish or self.dish).pk,quantity=quantity,guest_no=guest_no).status_code,302)
        return order.lines.last()

    def queue_act(self,order,line,action,**extra):
        r=self.client.post(reverse("order_prepare",args=[line.pk]),{"action":action,"revision":order.revision,**extra})
        order.refresh_from_db()
        line.refresh_from_db()
        return r

    def send(self,order):
        self.assertEqual(self.act(order,"send").status_code,302)

    def test_create_idempotent_current_seated_visit_no_contacts(self):
        url=reverse("visit_order",args=[self.visit.pk])
        r=self.client.get(url)
        self.assertEqual(r.status_code,200)
        self.assertEqual(ServiceOrder.objects.count(),0)
        order=self.open()
        again=self.open()
        self.assertEqual(order.pk,again.pk)
        self.assertEqual(order.table_label,self.table.label)
        self.assertEqual(order.guest_count,3)
        self.assertEqual(order.events.count(),1)
        r=self.client.get(reverse("service_order_detail",args=[order.pk]))
        self.assertNotContains(r,"PRIVATE_NAME_44")
        self.assertNotContains(r,"79001112233")
        self.assertIn("no-store",r["Cache-Control"])

    def test_waiter_scope_and_role_enforcement(self):
        order=self.open()
        detail=reverse("service_order_detail",args=[order.pk])
        visit=reverse("visit_order",args=[self.visit.pk])
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(detail).status_code,403)
        self.assertEqual(self.client.post(visit).status_code,403)
        self.client.force_login(self.bar)
        self.assertEqual(self.client.get(detail).status_code,200)
        self.assertEqual(self.client.get(reverse("order_history")).status_code,403)
        self.assertEqual(self.client.post(visit).status_code,302)
        self.client.force_login(self.waiter)
        self.assertEqual(self.client.get(reverse("order_queue")).status_code,403)
        self.assertEqual(self.client.get(reverse("order_history")).status_code,403)
        self.assertEqual(self.client.get(reverse("order_report")).status_code,403)
        self.shift.ended_at=timezone.now()
        self.shift.save(update_fields=["ended_at"])
        self.assertEqual(self.client.get(detail).status_code,403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(detail).status_code,200)
        self.assertEqual(self.client.get(reverse("order_report")).status_code,403)

    def test_bartender_active_orders_and_draft_edit(self):
        self.client.force_login(self.bar)
        page = self.client.get(reverse("active_orders"))
        self.assertContains(page, self.table.label)
        self.assertNotContains(page, "PRIVATE_NAME_44")
        order = self.open()
        line = self.add(order)
        self.assertEqual(self.act(order, "quantity", line=line.pk, quantity=3).status_code, 302)
        line.refresh_from_db()
        self.assertEqual(line.quantity, 3)
        self.send(order)
        self.assertEqual(self.act(order, "quantity", line=line.pk, quantity=1).status_code, 400)
        self.assertEqual(self.act(order, "void", line=line.pk, confirm="1").status_code, 302)
        self.dish.refresh_from_db()
        self.assertEqual(self.dish.stock_quantity, 2)
        self.assertEqual(self.act(order, "close", confirm="1").status_code, 302)
        self.assertEqual(self.client.get(reverse("order_report")).status_code, 403)

    def test_waiter_joined_resources_and_ownership_transfer(self):
        self.visit.extra_tables.add(self.table2)
        url=reverse("visit_order",args=[self.visit.pk])
        self.assertEqual(self.client.post(url).status_code,403)
        ShiftTable.objects.filter(shift=self.other_shift,table=self.table2).update(active=False)
        ShiftTable.objects.create(shift=self.shift,table=self.table2)
        order=self.open()
        self.assertIn(self.table2.label,order.table_label)
        ShiftTable.objects.filter(shift=self.shift).update(active=False)
        ShiftTable.objects.create(shift=self.other_shift,table=self.table)
        ShiftTable.objects.create(shift=self.other_shift,table=self.table2)
        self.assertEqual(self.client.get(reverse("service_order_detail",args=[order.pk])).status_code,403)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse("service_order_detail",args=[order.pk])).status_code,200)

    def test_no_order_for_waiting_future_inactive_or_closed_visit(self):
        self.client.force_login(self.admin)
        url=reverse("visit_order",args=[self.visit.pk])
        for updates in ({"shift_state":""},{"visit_date":business_date()+timedelta(days=1)},
                        {"status":"cancelled"}):
            GuestRequest.objects.filter(pk=self.visit.pk).update(status="confirmed",shift_state="seated",visit_date=business_date())
            GuestRequest.objects.filter(pk=self.visit.pk).update(**updates)
            self.assertEqual(self.client.post(url).status_code,409)
        GuestRequest.objects.filter(pk=self.visit.pk).update(status="confirmed",shift_state="seated",visit_date=business_date())
        HallTable.objects.filter(pk=self.table.pk).update(is_active=False)
        self.assertEqual(self.client.post(url).status_code,409)
        self.assertEqual(ServiceOrder.objects.count(),0)

    def test_send_all_or_nothing_aggregate_stock_and_no_double_debit(self):
        order=self.open()
        a=self.add(order,quantity=3)
        b=self.add(order,quantity=3)
        self.assertEqual(self.act(order,"send").status_code,400)
        self.dish.refresh_from_db()
        self.assertEqual(self.dish.stock_quantity,5)
        self.assertEqual(order.lines.filter(state="draft").count(),2)
        self.assertEqual(MenuItemEvent.objects.filter(action="order_send").count(),0)
        self.act(order,"void",line=b.pk)
        c=self.add(order,self.drink,quantity=2)
        old=order.revision
        self.send(order)
        self.dish.refresh_from_db();a.refresh_from_db();c.refresh_from_db()
        self.assertEqual(self.dish.stock_quantity,2)
        self.assertTrue(a.stock_debited)
        self.assertFalse(c.stock_debited)
        self.assertEqual((a.state,c.state),("queued","queued"))
        self.assertEqual(self.act(order,"send",revision=old).status_code,409)
        self.assertEqual(self.act(order,"send").status_code,400)
        self.assertEqual(MenuItemEvent.objects.filter(action="order_send").count(),1)
        self.assertEqual(MenuItemEvent.objects.get(action="order_send").details["order_id"],order.pk)
        self.assertTrue(StaffNotice.objects.filter(recipient=self.bar,message__contains="малый остаток").exists())

    def test_send_rechecks_price_and_visibility_before_any_write(self):
        order=self.open();self.add(order,quantity=1);self.add(order,self.drink)
        self.drink.price=Decimal("1.20");self.drink.save()
        self.assertEqual(self.act(order,"send").status_code,400)
        self.dish.refresh_from_db()
        self.assertEqual(self.dish.stock_quantity,5)
        self.drink.price=Decimal("1.15");self.drink.save()
        self.cat.is_visible=False;self.cat.save()
        self.assertEqual(self.act(order,"send").status_code,400)
        self.assertEqual(order.lines.filter(state="draft").count(),2)
        self.cat.is_visible=True;self.cat.save()
        self.send(order)
        self.assertEqual(order.lines.filter(state="queued").count(),2)

    def test_price_null_zero_stock_stopped_hidden_and_bad_guest_rejected(self):
        order=self.open()
        variants=[{"price":None},{"stock_quantity":0},{"is_stopped":True},{"is_visible":False}]
        for values in variants:
            MenuItem.objects.filter(pk=self.dish.pk).update(price=Decimal("10.01"),stock_quantity=5,is_stopped=False,is_visible=True)
            MenuItem.objects.filter(pk=self.dish.pk).update(**values)
            self.assertEqual(self.act(order,"add",item=self.dish.pk,quantity=1,guest_no=0).status_code,400)
        self.assertEqual(self.act(order,"add",item=self.drink.pk,quantity=100,guest_no=0).status_code,400)
        self.assertEqual(self.act(order,"add",item=self.drink.pk,quantity=1,guest_no=4).status_code,400)
        self.assertEqual(order.lines.count(),0)

    def test_queue_transitions_and_close_with_exact_split(self):
        order=self.open();a=self.add(order);b=self.add(order,self.drink,guest_no=2)
        self.send(order)
        self.assertEqual(self.act(order,"serve",line=a.pk).status_code,400)
        self.assertEqual(self.act(order,"close",confirm="1").status_code,400)
        self.client.force_login(self.bar)
        q=self.client.get(reverse("order_queue"))
        self.assertContains(q,self.table.label)
        self.assertContains(q,self.dish.name)
        self.assertNotContains(q,"PRIVATE_NAME_44")
        self.assertNotContains(q,"79001112233")
        self.assertEqual(self.queue_act(order,a,"ready").status_code,302)
        self.assertEqual(a.state,"queued")
        for line in (a,b):
            self.queue_act(order,line,"prepare")
            self.assertEqual(line.state,"preparing")
            self.queue_act(order,line,"ready")
            self.assertEqual(line.state,"ready")
        self.client.force_login(self.waiter)
        for line in (a,b):
            self.assertEqual(self.act(order,"serve",line=line.pk).status_code,302)
        bill=bill_rows(list(order.lines.all()),3)
        self.assertEqual(bill["total"],Decimal("11.16"))
        self.assertEqual([r["total"] for r in bill["guests"]],[Decimal("3.34"),Decimal("4.49"),Decimal("3.33")])
        self.assertEqual(sum(r["total"] for r in bill["guests"]),bill["total"])
        self.assertEqual(self.act(order,"close").status_code,400)
        self.assertEqual(self.act(order,"close",confirm="1").status_code,302)
        self.assertEqual(order.state,"closed")
        self.assertEqual(self.act(order,"add",item=self.drink.pk,quantity=1,guest_no=0).status_code,400)
        self.assertEqual(self.open().pk,order.pk)

    def test_reassign_guest_and_manager_void_without_stock_return(self):
        order=self.open();a=self.add(order,quantity=2);b=self.add(order,self.drink)
        self.send(order)
        self.assertEqual(self.act(order,"guest",line=a.pk,guest_no=2).status_code,302)
        self.assertEqual(self.act(order,"void",line=a.pk,confirm="1").status_code,400)
        self.client.force_login(self.admin)
        self.assertEqual(self.act(order,"void",line=a.pk).status_code,400)
        self.assertEqual(self.act(order,"void",line=a.pk,confirm="1").status_code,302)
        self.dish.refresh_from_db()
        self.assertEqual(self.dish.stock_quantity,3)
        a.refresh_from_db();self.assertEqual(a.state,"void")
        self.assertTrue(a.stock_debited)
        self.assertEqual(bill_rows(list(order.lines.all()),3)["total"],Decimal("1.15"))
        self.act(order,"void",line=b.pk,confirm="1")
        self.act(order,"close",confirm="1")
        self.assertEqual(order.state,"void")

    def test_stale_and_cross_order_line_rejected(self):
        order=self.open();stale=order.revision;a=self.add(order)
        self.assertEqual(self.act(order,"add",revision=stale,item=self.drink.pk,quantity=1,guest_no=0).status_code,409)
        self.client.force_login(self.admin)
        other_visit=GuestRequest.objects.create(name="other",phone="+79001112244",service="table",
            visit_date=business_date(),guests=2,status="confirmed",shift_state="seated",table=self.table2)
        other=self.open(other_visit)
        b=self.add(other,self.drink)
        self.assertEqual(self.act(order,"void",line=b.pk).status_code,404)
        self.assertEqual(order.lines.count(),1)

    def test_hall_and_workspace_link_only_assigned_and_free_requires_close(self):
        order=self.open()
        r=self.client.get(reverse("hall_snapshot"))
        row=r.json()["bookings"][str(self.table.pk)][0]
        self.assertEqual(row["order_url"],reverse("visit_order",args=[self.visit.pk]))
        self.assertTrue(row["order_open"])
        r=self.client.get(reverse("workspace"))
        self.assertContains(r,"Заказ и счёт")
        self.assertNotContains(r,"PRIVATE_NAME_44")
        self.client.force_login(self.other)
        rows=self.client.get(reverse("hall_snapshot")).json()["bookings"][str(self.table.pk)]
        self.assertNotIn("order_url",rows[0])
        self.client.force_login(self.waiter)
        def free():
            return self.client.post(reverse("hall_seat"),{"request":self.visit.pk,"version":self.visit.updated_at.isoformat(),"action":"free"})
        free();self.visit.refresh_from_db();self.assertEqual(self.visit.status,"confirmed")
        self.act(order,"close",confirm="1")
        free();self.visit.refresh_from_db();self.assertEqual(self.visit.status,"completed")

    def test_manager_cannot_close_or_unassign_visit_with_open_order(self):
        self.open()
        self.client.force_login(self.admin)
        reverse_status=reverse("update_request_status",args=[self.visit.pk])
        self.client.post(reverse_status,{"version":self.visit.updated_at.isoformat(),"status":"cancelled"})
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.status,"confirmed")
        self.client.post(reverse("set_request_table",args=[self.visit.pk]),{"version":self.visit.updated_at.isoformat(),"table":""})
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.table_id,self.table.pk)

    def test_retention_closed_detaches_open_kept_and_db_protects(self):
        order=self.open()
        with self.assertRaises(IntegrityError),transaction.atomic():
            GuestRequest.objects.filter(pk=self.visit.pk).delete()
        old=business_date()-timedelta(days=120)
        GuestRequest.objects.filter(pk=self.visit.pk).update(created_at=timezone.now()-timedelta(days=120),visit_date=old,is_walkin=True)
        call_command("purge_requests",days=90,stdout=StringIO())
        self.assertTrue(GuestRequest.objects.filter(pk=self.visit.pk).exists())
        self.client.force_login(self.admin)
        self.act(order,"close",confirm="1")
        GuestRequest.objects.filter(pk=self.visit.pk).update(status="completed")
        call_command("purge_requests",days=90,stdout=StringIO())
        order.refresh_from_db()
        self.assertIsNone(order.visit_id)
        self.assertEqual(order.state,"void")
        self.assertFalse(GuestRequest.objects.filter(pk=self.visit.pk).exists())

    def test_report_closed_only_and_integer_kopecks(self):
        order=self.open();a=self.add(order,self.drink,quantity=3)
        self.send(order)
        self.client.force_login(self.admin)
        self.queue_act(order,a,"prepare");self.queue_act(order,a,"ready")
        self.act(order,"serve",line=a.pk);self.act(order,"close",confirm="1")
        self.client.force_login(self.chief)
        r=self.client.get(reverse("order_report"))
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.context["totals"]["amount"],Decimal("3.45"))
        self.assertEqual(r.context["totals"]["portions"],3)
        self.assertContains(r,self.drink.name)
        self.assertNotContains(r,"PRIVATE_NAME_44")
        self.assertContains(self.client.get(reverse("order_history")),"3,45")

    def test_csrf_and_invalid_methods(self):
        c=Client(enforce_csrf_checks=True);c.force_login(self.waiter)
        url=reverse("visit_order",args=[self.visit.pk])
        self.assertEqual(c.post(url).status_code,403)
        self.assertEqual(c.get(url).status_code,200)
        self.assertEqual(c.post(url,{"csrfmiddlewaretoken":c.cookies["csrftoken"].value}).status_code,302)
        order=ServiceOrder.objects.get(visit=self.visit)
        self.assertEqual(c.post(reverse("service_order_detail",args=[order.pk]),{"action":"send","revision":order.revision}).status_code,403)


@override_settings(STORAGES=PLAIN_STATIC,REQUEST_NOTIFICATION_EMAIL="",GUEST_MAIL_ENABLED=False)
class ConcurrentOrderTests(TransactionTestCase):
    def test_two_orders_compete_for_last_portion(self):
        if connection.vendor=="sqlite" and connection.creation.is_in_memory_db(connection.settings_dict["NAME"]):
            self.skipTest("Use file-backed SQLite with MULLER_TEST_DB")
        admins=[make_user("race44-"+str(i),ADMIN) for i in range(2)]
        section=MenuSection.objects.create(group=MenuGroup.objects.create(title="Race44"),title="Race")
        dish=MenuItem.objects.create(section=section,name="Last portion",price=Decimal("20"),stock_quantity=1,stock_threshold=0)
        clients=[Client(),Client()];orders=[]
        for i,client in enumerate(clients):
            client.force_login(admins[i])
            table=HallTable.objects.create(label=f"Race44-{i}",kind="table")
            visit=GuestRequest.objects.create(name="x",phone="",is_walkin=True,service="table",visit_date=business_date(),guests=1,
                table=table,status="confirmed",shift_state="seated")
            client.post(reverse("visit_order",args=[visit.pk]))
            order=ServiceOrder.objects.get(visit=visit)
            client.post(reverse("service_order_detail",args=[order.pk]),{"action":"add","revision":order.revision,"item":dish.pk,"quantity":1,"guest_no":0})
            order.refresh_from_db();orders.append(order)
        barrier=Barrier(2)
        def run(i):
            try:
                barrier.wait(timeout=10)
                return clients[i].post(reverse("service_order_detail",args=[orders[i].pk]),{"action":"send","revision":orders[i].revision}).status_code
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            result=list(pool.map(run,(0,1)))
        self.assertEqual(sorted(result),[302,400])
        dish.refresh_from_db();self.assertEqual(dish.stock_quantity,0)
        self.assertEqual(ServiceOrderLine.objects.filter(state="queued").count(),1)
        self.assertEqual(ServiceOrderLine.objects.filter(state="draft").count(),1)
        self.assertEqual(MenuItemEvent.objects.filter(action="order_send").count(),1)
