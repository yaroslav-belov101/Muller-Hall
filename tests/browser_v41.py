"""Management analytics browser acceptance, run in Chromium CI."""
import os
from datetime import timedelta,time
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from operations.booking import business_date
from operations.models import GuestRequest,HallTable
from operations.roles import CHIEF,ADMIN
from operations.tests import PLAIN_STATIC


@override_settings(STORAGES=PLAIN_STATIC,REQUEST_NOTIFICATION_EMAIL="",GUEST_MAIL_ENABLED=False)
class ManagementBrowserTests(StaticLiveServerTestCase):
    def test_mobile_chart_switch_export_and_no_show(self):
        from playwright.sync_api import sync_playwright,expect
        User=get_user_model()
        manager=User.objects.create_user(username="chief-browser41",password="test-only-pass",is_staff=True)
        manager.groups.add(Group.objects.get(name=CHIEF))
        admin=User.objects.create_user(username="admin-browser41",password="test-only-pass",is_staff=True)
        admin.groups.add(Group.objects.get(name=ADMIN))
        day=business_date()-timedelta(days=2)
        table=HallTable.objects.filter(is_active=True,kind="table").first()
        item=GuestRequest.objects.create(name="PRIVATE_BROWSER41",phone="+79000000000",service="table",
            visit_date=day,visit_time=time(18),guests=2,table=table,status="confirmed")
        with sync_playwright() as p:
            browser=p.chromium.launch(executable_path=os.getenv("MULLER_CHROMIUM_PATH") or None,args=["--no-sandbox","--disable-dev-shm-usage"])
            try:
                page=browser.new_page(viewport={"width":390,"height":844},accept_downloads=True)
                errors=[]
                page.on("pageerror",lambda e: errors.append(str(e)))
                page.goto(self.live_server_url+reverse("login"))
                page.locator("[name=username]").fill(manager.username)
                page.locator("[name=password]").fill("test-only-pass")
                page.locator("button[type=submit]").click()
                page.goto(self.live_server_url+reverse("request_detail",args=[item.pk]))
                page.on("dialog",lambda dialog:dialog.accept())
                page.get_by_role("button",name="Отметить неявку",exact=True).click()
                expect(page.locator(".summary-actions")).to_contain_text("Неявка")
                page.goto(self.live_server_url+reverse("analytics_management")+f"?date_from={day}&date_to={day}&group=day")
                expect(page.locator("#mgmt-chart-controls")).to_be_visible()
                page.get_by_role("button",name="Отмены и неявки").click()
                expect(page.get_by_role("button",name="Отмены и неявки")).to_have_attribute("aria-pressed","true")
                expect(page.locator("#mgmt-chart-legend")).to_contain_text("Отмеченные неявки")
                expect(page.locator("#mgmt-chart .chart-bar.legend-no-show")).to_contain_text("1")
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"),391)
                with page.expect_download() as downloaded:
                    page.get_by_role("link",name="Скачать CSV").click()
                self.assertNotIn("PRIVATE_BROWSER41",open(downloaded.value.path(),encoding="utf-8-sig").read())
                self.assertEqual(errors,[])
                other=browser.new_page()
                other.goto(self.live_server_url+reverse("login"))
                other.locator("[name=username]").fill(admin.username)
                other.locator("[name=password]").fill("test-only-pass")
                other.locator("button[type=submit]").click()
                self.assertEqual(other.goto(self.live_server_url+reverse("analytics_management")).status,403)
            finally:
                browser.close()
