"""Mobile calendar and plan/time workflow, executed in Chromium CI."""
import os
from datetime import timedelta
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from operations.models import PlannedShift
from operations.roles import ADMIN, WAITER
from operations.tests import PLAIN_STATIC


@override_settings(STORAGES=PLAIN_STATIC, REQUEST_NOTIFICATION_EMAIL="", GUEST_MAIL_ENABLED=False)
class StaffPlanningBrowserTests(StaticLiveServerTestCase):
    def test_mobile_plan_add_edit_and_report(self):
        from playwright.sync_api import sync_playwright, expect
        User=get_user_model()
        manager=User.objects.create_user(username="manager-browser40",password="test-only-pass",is_staff=True)
        manager.groups.add(Group.objects.get(name=ADMIN))
        waiter=User.objects.create_user(username="waiter-browser40",password="test-only-pass",is_staff=True)
        waiter.groups.add(Group.objects.get(name=WAITER))
        day=timezone.localdate()+timedelta(days=2)
        with sync_playwright() as p:
            browser=p.chromium.launch(executable_path=os.getenv("MULLER_CHROMIUM_PATH") or None,
                args=["--no-sandbox","--disable-dev-shm-usage"])
            try:
                page=browser.new_page(viewport={"width":390,"height":844})
                errors=[]
                page.on("pageerror",lambda e: errors.append(str(e)))
                page.goto(self.live_server_url+reverse("login"))
                page.locator("[name=username]").fill(manager.username)
                page.locator("[name=password]").fill("test-only-pass")
                page.locator("button[type=submit]").click()
                page.goto(self.live_server_url+reverse("staff_plan_add"))
                page.get_by_label("Сотрудник").select_option(str(waiter.pk))
                page.get_by_label("Начало",exact=True).fill(f"{day.isoformat()}T18:00")
                page.get_by_label("Окончание",exact=True).fill(f"{(day+timedelta(days=1)).isoformat()}T02:00")
                page.get_by_role("button",name="Сохранить",exact=True).click()
                expect(page.locator(".staff-plan-card")).to_have_count(1)
                expect(page.locator(".staff-plan-time")).to_contain_text("18:00–02:00")
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"),391)
                page.get_by_role("link",name="Изменить",exact=True).click()
                page.get_by_label("Окончание",exact=True).fill(f"{(day+timedelta(days=1)).isoformat()}T03:00")
                page.get_by_role("button",name="Сохранить",exact=True).click()
                expect(page.locator(".staff-plan-time")).to_contain_text("18:00–03:00")
                page.goto(self.live_server_url+reverse("staff_time_report")+f"?date_from={day}&date_to={day+timedelta(days=1)}&employee={waiter.pk}")
                expect(page.locator(".staff-time-kpis")).to_contain_text("9 ч 00 мин")
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"),391)
                self.assertEqual(errors,[])
            finally:
                browser.close()
        self.assertEqual(PlannedShift.objects.count(),1)
