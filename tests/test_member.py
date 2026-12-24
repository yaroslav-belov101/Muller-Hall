from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from operations.booking import business_date
from operations.models import (ClubReceipt, GuestCall, GuestRequest, Member, MemberVisit, HallTable,
                               MenuItem, ServiceOrderLine)
from operations.tests import PLAIN_STATIC, valid_payload


@override_settings(STORAGES=PLAIN_STATIC, REQUEST_NOTIFICATION_EMAIL="")
class MemberTests(TestCase):
    def setUp(self):
        cache.clear()
        self.m = Member.objects.create(identity="member@example.org")
        session = self.client.session
        session.update(dict(member=self.m.pk, generation=1))
        session.save()
        self.t = HallTable.objects.get(label="40")
        self.t.seats = 6
        self.t.save()
        self.item = MenuItem.objects.filter(is_visible=True, price__isnull=False, is_stopped=False).first()

    def visit(self, state="confirmed"):
        v = GuestRequest.objects.create(name="Гость", phone="+79000000000", service="table", table=self.t,
            guests=2, visit_date=business_date(), visit_time="18:00", status=state,
            shift_state="seated" if state == "confirmed" else "")
        return MemberVisit.objects.create(member=self.m, visit=v)

    def manager(self):
        self.client.force_login(get_user_model().objects.create_superuser("chief", password="test-only"))

    @patch("operations.member_auth.deliver")
    def test_code_and_revoke(self, deliver):
        self.client.logout()
        self.client.post("/my/login/", dict(action="send", identity=self.m.identity, consent="on"))
        code = deliver.call_args.args[1]
        self.client.post("/my/login/", dict(action="verify", code="wrong"))
        self.assertNotIn("member", self.client.session)
        self.client.post("/my/login/", dict(action="verify", code=code))
        self.assertEqual(self.client.session["member"], self.m.pk)
        self.assertContains(self.client.get("/my/"), "MÜLLER CLUB")
        self.client.post("/my/", dict(action="all"))
        self.m.refresh_from_db()
        self.assertEqual(self.m.generation, 2)

    def test_specific_seat_and_ownership(self):
        data = valid_payload(service="table", mode="scheduled", place="40")
        response = self.client.get("/api/places/", data)
        self.assertTrue(any(x["label"] == "40" and x["free"] for x in response.json()["places"]))
        self.assertEqual(self.client.post("/api/requests/", data, content_type="application/json").status_code, 201)
        self.assertEqual(self.m.visits.get().visit.table_id, self.t.pk)
        self.assertEqual(self.client.post("/api/requests/", data, content_type="application/json").status_code, 409)
        self.assertEqual(self.m.visits.count(), 1)

    def test_other_guest(self):
        link = self.visit()
        link.member = Member.objects.create(identity="another@example.org")
        link.save()
        self.assertEqual(self.client.post("/my/", dict(action="bill", visit=link.visit_id)).status_code, 404)
        self.assertFalse(GuestCall.objects.exists())
        self.assertNotContains(self.client.get("/my/"), 'id="visit-')
        self.assertEqual(self.client.get("/staff/guests/").status_code, 302)

    def test_order_and_call(self):
        link = self.visit()
        self.client.post("/my/", dict(action="add", item=self.item.pk))
        self.assertContains(self.client.get("/my/"), self.item.name)
        self.client.post("/my/", dict(action="food", visit=link.visit_id))
        call = GuestCall.objects.get()
        for _ in range(2):
            self.client.post("/my/", dict(action="bill", visit=link.visit_id))
        self.assertEqual(GuestCall.objects.count(), 2)
        self.manager()
        self.assertContains(self.client.get("/staff/guests/"), "Принять")
        self.assertEqual(self.client.get(f"/staff/guests/qr/{self.t.pk}/")["Content-Type"], "image/png")
        self.client.post("/staff/guests/", dict(action="accept", call=call.pk))
        self.assertEqual(ServiceOrderLine.objects.get().state, "draft")

    def test_stop_list(self):
        link = self.visit()
        self.client.post("/my/", dict(action="add", item=self.item.pk))
        MenuItem.objects.filter(pk=self.item.pk).update(is_stopped=True)
        self.client.post("/my/", dict(action="food", visit=link.visit_id))
        self.assertFalse(GuestCall.objects.exists())

    def test_review_and_receipt(self):
        from operations.models import ClubRules
        ClubRules.objects.create(pk=1, points_enabled=True, cashback=3)
        link = self.visit("completed")
        for score in [4, 2]:
            self.client.post("/my/", dict(action="review", visit=link.visit_id, score=score))
        link.refresh_from_db()
        self.assertEqual(link.score, 4)
        self.manager()
        for _ in range(2):
            self.client.post("/staff/guests/", dict(action="receipt", link=link.pk, amount=1000, spent=0, paid_confirm="on"))
        self.assertEqual(ClubReceipt.objects.get().earned, 30)
        self.assertContains(self.client.get("/my/"), "Баллы · 30")

    def test_profile_and_favorites(self):
        self.client.post("/my/", dict(action="profile", name="Тест", wishes="У окна"))
        self.assertContains(self.client.get("/"), "У окна")
        self.client.post("/my/", dict(action="favorite", item=self.item.pk))
        self.assertContains(self.client.get("/my/"), self.item.name)
        self.assertContains(self.client.get("/menu/"), "♥")
        self.client.post("/my/", dict(action="delete", confirm="yes"))
        self.assertFalse(Member.objects.exists())

    @patch("operations.member_auth.deliver")
    def test_only_recent_verified_visit(self, deliver):
        self.client.logout()
        for _ in range(2):
            response = self.client.post("/api/requests/", valid_payload(), content_type="application/json")
            self.assertEqual(response.status_code, 201)
        self.client.post("/my/login/", dict(action="send", identity="+79000000000", consent="on"))
        self.client.post("/my/login/", dict(action="verify", code=deliver.call_args.args[1], attach="yes"))
        self.assertEqual(MemberVisit.objects.get().visit_id, GuestRequest.objects.order_by("-pk").first().pk)

    @patch("operations.member_auth.deliver")
    def test_recent_mismatch(self, deliver):
        self.client.logout()
        self.client.post("/api/requests/", valid_payload(), content_type="application/json")
        self.client.post("/my/login/", dict(action="send", identity="+79000000001", consent="on"))
        self.client.post("/my/login/", dict(action="verify", code=deliver.call_args.args[1], attach="yes"))
        self.assertFalse(MemberVisit.objects.exists())

    def test_snapshot_is_public_only(self):
        response = self.client.get("/my/menu-copy/")
        self.assertNotContains(response, self.m.identity)
        self.assertNotContains(response, "csrfmiddlewaretoken")
        self.assertContains(response, self.item.name)

    def test_quantity_buttons_respect_limits_and_price_change(self):
        def change(action):
            self.client.post("/my/", {"item": self.item.pk, "action": action})
            self.m.refresh_from_db()
            return self.m.basket.get(str(self.item.pk), {}).get("qty")
        self.assertIsNone(change("more"))
        self.assertEqual(change("add"), 1)
        self.assertEqual(change("more"), 2)
        self.assertEqual(change("less"), 1)
        self.assertEqual(change("less"), 1)
        self.item.stock_quantity = 1
        self.item.stock_threshold = 0
        self.item.save()
        self.assertEqual(change("more"), 1)
        self.item.stock_quantity = 3
        self.item.price += 1
        self.item.save()
        self.assertEqual(change("more"), 1)
        self.assertIsNone(change("remove"))

    @patch("operations.member_auth.deliver")
    def test_password_needs_fresh_code_and_rejects_bad_password(self, deliver):
        from django.contrib.auth.hashers import check_password
        pw = "Hall-guest-Test-only-492"
        data = dict(action="set_password",new_password=pw,repeat_password=pw)
        self.client.post("/my/",data)
        self.m.refresh_from_db()
        self.assertFalse(self.m.password_hash)
        self.client.logout()
        self.client.post("/my/login/", dict(action="send",identity=self.m.identity,consent="on"))
        self.client.post("/my/login/", dict(action="verify",code=deliver.call_args.args[1]))
        self.client.post("/my/",data)
        self.m.refresh_from_db()
        self.assertTrue(check_password(pw,self.m.password_hash))
        self.assertEqual(self.m.generation,2)
        self.client.post("/my/",dict(action="logout"))
        self.client.post("/my/login/",dict(action="password",login=self.m.identity,password="bad"))
        self.assertNotIn("member",self.client.session)
        self.client.post("/my/login/",dict(action="password",login=self.m.identity,password=pw))
        self.assertEqual(self.client.session["member"], self.m.pk)
        self.client.post("/my/",dict(action="disable_password"))
        self.m.refresh_from_db()
        self.assertTrue(self.m.password_hash)

    def test_live_events_scope_and_delay(self):
        from django.contrib.auth.models import Group
        from django.utils import timezone
        from datetime import timedelta
        from operations.models import StaffShift,ShiftTable
        from operations.roles import WAITER,BARTENDER
        link = self.visit()
        call=GuestCall.objects.create(visit=link.visit,kind="bill")
        GuestCall.objects.filter(pk=call.pk).update(created=timezone.now()-timedelta(minutes=4))
        self.assertEqual(self.client.get("/staff/live/").status_code,302)
        waiter=get_user_model().objects.create_user("test-waiter",is_staff=True)
        waiter.groups.add(Group.objects.get(name=WAITER))
        self.client.force_login(waiter)
        self.assertFalse(self.client.get("/staff/live/").json()["tables"])
        shift=StaffShift.objects.create(employee=waiter)
        ShiftTable.objects.create(shift=shift,table=self.t)
        snapshot=self.client.get("/staff/live/").json()
        self.assertTrue(snapshot["events"][0]["repeat"])
        self.assertEqual(snapshot["counts"]["delayed"],1)
        self.assertEqual(snapshot["tables"][str(self.t.pk)]["calls"],["Принести счёт"])
        bartender=get_user_model().objects.create_user("test-bar",is_staff=True)
        bartender.groups.add(Group.objects.get(name=BARTENDER))
        self.client.force_login(bartender)
        self.assertEqual(self.client.get("/staff/live/").json()["counts"]["calls"],0)
        self.manager()
        self.assertEqual(self.client.get("/staff/live/").json()["counts"]["calls"],1)

    @override_settings(MULLER_LOCAL=True)
    def test_demo_gifts_once(self):
        from operations.models import ClubRules
        ClubRules.objects.create(pk=1, points_enabled=True, cashback=3)
        from operations.club import settle,club
        from django.core import signing
        friend=Member.objects.create(identity="invited@example.test",birthday=business_date())
        session=self.client.session
        session["member"]=friend.pk
        session.save()
        self.client.post("/my/", dict(action="invite",invite=signing.dumps(self.m.pk,salt="friend")))
        friend.refresh_from_db()
        self.assertEqual(friend.invited_by_id,self.m.pk)
        for _ in range(2):
            link=self.visit("completed")
            link.member=friend
            link.save()
            settle(link,100,0)
        self.assertEqual(friend.bonuses.count(),2)
        self.assertEqual(club(self.m)["balance"],50)

    def test_report_and_private_scope(self):
        self.assertEqual(self.client.get("/staff/analytics/service/").status_code,302)
        self.manager()
        from django.utils import timezone
        GuestCall.objects.create(visit=self.visit().visit,kind="bill",handled=timezone.now())
        self.assertContains(self.client.get("/staff/analytics/service/"),"Среднее ожидание")

    def test_kitchen_modifiers_and_repeat(self):
        link=self.visit()
        for data in [dict(action="add",item=self.item.pk),dict(action="modifier",item=self.item.pk,modifier="Без лука"),
                     dict(action="food",visit=link.visit_id,note="Вместе")]:
            self.client.post("/my/",data)
        self.manager()
        self.client.post("/staff/guests/",dict(action="accept",call=GuestCall.objects.get().pk))
        row=ServiceOrderLine.objects.get()
        self.assertEqual(row.kitchen_note,"Без лука · Вместе")
        from django.utils import timezone
        row.state="served"
        row.sent_at=timezone.now()
        row.save()
        link.visit.status="completed"
        link.visit.save()
        self.client.post("/my/",dict(action="repeat_food",visit=link.visit_id))
        self.m.refresh_from_db()
        self.assertEqual(self.m.basket[str(self.item.pk)]["qty"],1)

    def test_profile_dates_and_return_section(self):
        from datetime import timedelta
        from django.utils import timezone
        tomorrow = timezone.localdate() + timedelta(days=1)
        bad = self.client.post("/my/", dict(action="profile", birthday=tomorrow, name="Анна"))
        self.assertContains(bad, "Дата рождения не может быть в будущем")
        self.assertContains(bad, "data-invalid")
        self.m.refresh_from_db()
        self.assertEqual(self.m.name, "")
        good = self.client.post("/my/", dict(action="profile", birthday="1998-06-02", name="Анна"))
        self.assertEqual(good.url, "/my/profile/")
        self.m.refresh_from_db()
        self.assertEqual(self.m.name, "Анна")
