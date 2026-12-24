import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from operations.keeper import parse_order, fetch
from operations.models import (ClubPromo, ClubReceipt, GuestRequest, MemberVisit, Member,
                               KeeperMatch, HallTable, PromoUse)
from operations.tests import valid_payload, PLAIN_STATIC
from operations.club import club


@override_settings(STORAGES=PLAIN_STATIC, REQUEST_NOTIFICATION_EMAIL="")
class PlusTests(TestCase):
    def setUp(self):
        cache.clear()
        self.m = Member.objects.create(identity="local@example.test")
        self.staff = get_user_model().objects.create_superuser("boss", password="for-tests")
        s = self.client.session
        s.update(dict(member=self.m.pk, generation=1))
        s.save()
        self.order = uuid.uuid4()

    def completed(self):
        v = GuestRequest.objects.create(name="Тест", phone="+79000000000", service="table", status="completed")
        return MemberVisit.objects.create(member=self.m, visit=v)

    def test_two_services_and_replay(self):
        data = valid_payload(mode="scheduled", service="table", extra_service="bowling", extra_time="16:00",
                             submission_key=str(uuid.uuid4()))
        for expected in [201,200]:
            self.assertEqual(self.client.post("/api/requests/",data,content_type="application/json").status_code,expected)
        self.assertEqual(self.m.visits.count(),2)
        self.assertEqual(GuestRequest.objects.exclude(bundle=None).order_by().values("bundle").distinct().count(),1)
        data["extra_time"]="17:00"
        self.assertEqual(self.client.post("/api/requests/",data,content_type="application/json").status_code,409)
        self.assertContains(self.client.get("/my/"), "Совместная заявка", count=2)

    def test_conflict_creates_neither(self):
        HallTable.objects.update(online_service="")
        table = HallTable.objects.create(label="B123",online_service="bowling",seats=8)
        data=valid_payload(mode="scheduled",service="table", extra_service="bowling",extra_time="16:00",
                           submission_key=str(uuid.uuid4()))
        GuestRequest.objects.create(service="bowling",table=table,visit_date=data["date"],visit_time="16:00",
                                    guests=4,status="confirmed",name="A",phone="+79000000000")
        self.assertEqual(self.client.post("/api/requests/",data,content_type="application/json").status_code,400)
        self.assertEqual(GuestRequest.objects.count(),1)

    def test_gift_promo(self):
        from operations.models import ClubRules
        ClubRules.objects.create(pk=1, points_enabled=True, cashback=3)
        self.client.force_login(self.staff)
        self.client.post("/staff/guests/",dict(action="new_promo",code="test",points="10",limit=3,expires=timezone.localdate()))
        self.client.post("/staff/guests/",dict(action="gift",every="2",points="50"))
        self.client.post("/my/",dict(action="redeem",code="TeSt"))
        self.assertFalse(PromoUse.objects.exists())
        for _ in range(2):
            self.client.post("/staff/guests/",dict(action="receipt",link=self.completed().pk,paid_confirm="yes",amount="1000",spent="0"))
            self.client.post("/my/",dict(action="redeem",code="TeSt"))
        self.assertEqual(club(self.m)["balance"],120)
        self.assertEqual(ClubReceipt.objects.filter(gift=50).count(),1)
        self.assertEqual(ClubPromo.objects.get().uses.count(),1)

    def test_invalid_payments(self):
        xml = '<RK7QueryResult Status="Ok" CMD="GetOrder"><Order guid="%s" paid="1" finished="1" unpaidSum="0" orderSum="12345"/></RK7QueryResult>' % self.order
        self.assertEqual(parse_order(xml.encode(),self.order),12345)
        for bad in [xml.replace('paid="1"','paid="0"'),xml.replace('Sum="0"','Sum="1"'),
                    xml.replace('finished="1"','finished="0"'),xml.replace(str(self.order),str(uuid.uuid4()))]:
            with self.assertRaises(ValueError):
                parse_order(bad.encode(),self.order)

    @override_settings(MULLER_LOCAL=True)
    def test_demo_preview_is_read_only(self):
        from operations.models import ClubRules
        ClubRules.objects.create(pk=1, points_enabled=True, cashback=3)
        link = self.completed()
        path = f"/staff/guests/keeper/{link.pk}/"
        self.assertEqual(self.client.get(path).status_code,302)
        self.client.force_login(self.staff)
        guid = self.client.get(path).context["guid"]
        preview = self.client.post(path,dict(guid=guid))
        self.assertContains(preview,"1250,50")
        self.assertFalse(ClubReceipt.objects.exists())
        for _ in range(2):
            self.client.post(path,dict(guid=guid,ticket=preview.context["ticket"],confirm="yes"))
        self.assertEqual(KeeperMatch.objects.get().amount_minor,125050)
        self.assertEqual(ClubReceipt.objects.get().kopecks,50)
        self.assertEqual(club(self.m)["balance"],37)

    @patch.dict("os.environ",RK7_URL="https://rk.example.test/rk7api/v0/xmlinterface.xml",RK7_USER="service",RK7_PASSWORD="unreal")
    @patch("operations.keeper.HTTPSConnection")
    def test_read_only_request(self, connection):
        response = connection.return_value.getresponse.return_value
        response.status=200
        response.read.return_value=b"response"
        self.assertEqual(fetch(self.order),b"response")
        args = connection.return_value.request.call_args
        self.assertEqual(args.args,("POST","/rk7api/v0/xmlinterface.xml"))
        self.assertIn(b'CMD="GetOrder"',args.kwargs["body"])
        self.assertNotIn(b'PayOrder',args.kwargs["body"])

    def test_staff_access(self):
        from django.contrib.auth.models import Group
        from operations.roles import WAITER, ADMIN, BARTENDER
        link = self.completed()
        path = f"/staff/guests/keeper/{link.pk}/"
        for role, expected in [(WAITER,403),(BARTENDER,403),(ADMIN,200)]:
            employee = get_user_model().objects.create_user(username=role,is_staff=True)
            employee.groups.add(Group.objects.get(name=role))
            self.client.force_login(employee)
            self.assertEqual(self.client.get(path).status_code, expected)
            self.client.post("/staff/guests/",dict(action="new_promo",code="NOTALLOWED",points=10,limit=1,expires=timezone.localdate()))
            self.assertFalse(ClubPromo.objects.exists())

    def test_revision_and_logout(self):
        link = self.completed()
        old = self.client.get("/my/updates/").json()
        link.visit.status="cancelled"
        link.visit.save()
        self.assertNotEqual(old,self.client.get("/my/updates/").json())
        self.client.post("/my/",dict(action="logout"))
        self.assertEqual(self.client.get("/my/updates/").status_code,401)

    def test_default_and_flat_rate(self):
        from operations.club import settle
        from operations.models import ClubRules
        self.client.force_login(self.staff)
        self.assertNotContains(self.client.get("/my/"), "Баллы ·")
        self.assertEqual(settle(self.completed(), 200000, 0).earned, 0)
        self.client.post("/staff/guests/", {"action":"rules", "points_enabled":"on", "cashback":"4"})
        self.assertEqual(settle(self.completed(), 1000, 0).earned, 40)
        self.assertNotIn("level", club(self.m))
        self.client.post("/staff/guests/", {"action":"rules"})
        self.assertFalse(ClubRules.objects.get().points_enabled)
        with self.assertRaises(ValueError):
            settle(self.completed(), 1000, 1)
        self.assertEqual(club(self.m)["balance"], 40)
        self.assertEqual(settle(self.completed(), 1000, 0).earned, 0)

    def test_public_offer_and_card(self):
        from django.core import signing
        self.client.force_login(self.staff)
        desk = "/staff/guests/"
        token = signing.dumps([self.m.pk, self.m.generation], salt="club-card-v1")
        self.client.post(desk, dict(action="new_promo", public="on", code="COFFEE", title="Капучино",
                                    limit="4", expires=timezone.localdate()))
        self.assertContains(self.client.get("/my/offers/"), "Акции для вас")
        for _ in range(2):
            self.client.post("/my/", dict(action="redeem", code="coffee"))
        gift = self.m.gifts.get()
        self.assertEqual(gift.title, "Капучино")
        self.assertNotContains(self.client.get("/my/offers/"), "Акции для вас")
        self.assertContains(self.client.get(desk, {"card": token}), "Подтвердить выдачу")
        payload = dict(action="use_gift",gift_id=gift.pk,card=token)
        self.client.post(desk, payload)
        gift.refresh_from_db()
        self.assertEqual(gift.used_by, self.staff)
        when = gift.used_at
        self.client.post(desk, payload)
        gift.refresh_from_db()
        self.assertEqual(gift.used_at, when)
        self.client.post(desk, dict(action="issue_gift",card=token,title="Десерт",expires=timezone.localdate()))
        self.assertEqual(self.m.gifts.filter(used_at=None).get().title, "Десерт")
        self.assertEqual(club(self.m)["balance"],0)
