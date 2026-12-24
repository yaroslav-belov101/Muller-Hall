from datetime import timedelta
from django.contrib.auth import get_user_model
from django.test import TestCase, Client, override_settings
from django.utils import timezone
from operations.models import (Member, GuestThread, GuestRequest, MemberVisit, HallEvent, Evening, MenuItem)
from operations.tests import PLAIN_STATIC
from operations.portal import TITLES, url


@override_settings(STORAGES=PLAIN_STATIC)
class PortalTests(TestCase):
    def setUp(self):
        self.m = Member.objects.create(identity="me@example.test",name="Ирина")
        self.other = Member.objects.create(identity="other@example.test")
        self.staff = Client()
        self.staff.force_login(get_user_model().objects.create_superuser("lead",password="test"))
        self.login(self.m)

    def login(self,m):
        session=self.client.session
        session.update(dict(member=m.pk,generation=m.generation))
        session.save()

    def post(self,key,action,**kw):
        return self.client.post(url(key),dict(portal=1,action=action,**kw))

    def test_routes(self):
        for key in TITLES:
            with self.subTest(key=key):
                self.assertContains(self.client.get(url(key)),f'data-page="{key}"')
        self.assertEqual(self.client.get("/my/etc/").status_code,404)
        self.assertContains(self.staff.get("/staff/portal/"),"Клиентское приложение")
        self.assertNotEqual(self.client.get("/staff/portal/").status_code,200)
        dish=MenuItem.objects.filter(is_visible=True,is_stopped=False).first()
        self.assertContains(self.client.get(f"/my/menu/{dish.pk}/"),dish.name)

    def test_link_owner(self):
        v=GuestRequest.objects.create(name="Ирина",service="table",phone="+79001112233",guests=2)
        MemberVisit.objects.create(member=self.m,visit=v)
        self.assertEqual(self.client.get(f"/my/bookings/{v.pk}/").status_code,200)
        self.login(self.other)
        for key in ["bookings","orders"]:
            self.assertEqual(self.client.get(f"/my/{key}/{v.pk}/").status_code,404)

    def test_events(self):
        e=HallEvent.objects.create(title="Джаз",starts=timezone.now()+timedelta(days=2),capacity=3)
        self.post("events","seat",event=e.pk,count=2)
        self.login(self.other)
        self.post("events","seat",event=e.pk,count=2)
        self.assertEqual(e.eventseat_set.count(),1)
        self.assertContains(self.client.get("/my/events/"),"Джаз")

    def test_certificate(self):
        self.post("certificates","thread",amount=1500,body="С праздником")
        t=GuestThread.objects.get()
        self.staff.post("/staff/portal/",dict(action="activate",thread=t.pk,confirmed=1))
        self.staff.post("/staff/portal/",dict(action="debit",version=1500,thread=t.pk,amount=500,confirmed=1,code=t.code))
        self.staff.post("/staff/portal/",dict(action="debit",version=1000,thread=t.pk,amount=1200,confirmed=1,code=t.code))
        t.refresh_from_db()
        self.assertEqual(t.balance,1000)
        self.assertContains(self.client.get("/my/certificates/"),str(t.code))
        self.login(self.other)
        self.assertNotContains(self.client.get("/my/certificates/"),str(t.code))
        self.assertEqual(self.post("certificates","reply",thread=t.pk,body="hi").status_code,404)

    def test_group(self):
        day=timezone.localdate()+timedelta(days=3)
        while day.weekday()==0:
            day+=timedelta(days=1)
        params=dict(title="Ужин",date=day,service0="table",time0="18:00",duration0=60,people=3)
        self.post("friends","plan",**params,service1="table",time1="18:30",duration1=60)
        self.assertFalse(Evening.objects.exists())
        self.post("friends","plan",**params)
        event=Evening.objects.get()
        self.login(self.other)
        self.post("friends","rsvp",token=event.token,answer="yes",name="Олег")
        self.assertTrue(event.companion_set.get().accepted)
        self.assertEqual(self.post("friends","rotate",token=event.token).status_code,403)

    def test_support_thread_and_device(self):
        self.post("support","thread",topic="Бронь",body="Можно у окна?")
        thread=self.m.guestthread_set.get()
        self.staff.post("/staff/portal/",dict(action="answer",thread=thread.pk,body="Да, записали"))
        self.assertContains(self.client.get("/my/support/"),"Да, записали")
        self.assertContains(self.client.get("/my/notifications/"),"Есть ответ")
        device=self.m.devices.create(label="Test",generation=self.m.generation,expires=timezone.now()+timedelta(days=1))
        second=Client()
        session=second.session
        session.update(dict(member=self.m.pk,generation=self.m.generation,guest_device=device.pk))
        session.save()
        self.assertEqual(second.get("/my/profile/").status_code,200)
        self.post("settings","revoke",device=device.pk)
        self.assertEqual(second.get("/my/profile/").status_code,302)
        self.assertEqual(self.client.get("/my/profile/").status_code,200)

    def test_portal_settings(self):
        self.staff.post("/staff/portal/",dict(action="configure",headline="Праздничная афиша",disabled="hall"))
        self.assertNotContains(self.client.get("/my/"),"/my/hall/")
        self.assertContains(self.client.get("/my/"),"Праздничная афиша")
        self.assertEqual(self.client.get("/my/hall/").status_code,404)
        self.post("settings","preferences",theme="dark",large=1)
        self.assertContains(self.client.get("/my/"),"theme-dark large")
