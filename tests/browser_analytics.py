"""Проверка отчёта в Chromium: фильтрация, скачивание, мобильная ширина и доступы."""
import os
from datetime import time, timedelta
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from operations.booking import business_date
from operations.models import GuestRequest, HallTable
from operations.roles import CHIEF, ADMIN
from operations.tests import PLAIN_STATIC


@override_settings(STORAGES=PLAIN_STATIC)
class AnalyticsBrowserTests(StaticLiveServerTestCase):
    def setUp(self):
        for name, role in (("chief-v24", CHIEF), ("admin-v24", ADMIN)):
            user = get_user_model().objects.create_user(name, password="V24-browser-secret!", is_staff=True)
            user.groups.add(Group.objects.get(name=role))
        table, _ = HallTable.objects.get_or_create(label="40")
        for i in range(10):
            GuestRequest.objects.create(name="PRIVATE", phone="+79001112233", visit_date=business_date()-timedelta(days=i),
                visit_time=time(18), duration_minutes=120, service="table", table=table, status="completed", guests=3)

    def test_report_and_download(self):
        from playwright.sync_api import sync_playwright, expect
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv("MULLER_CHROMIUM_PATH") or None,
                args=["--no-sandbox", "--disable-dev-shm-usage"])
            try:
                page = browser.new_page(viewport={"width":1440,"height":900}, locale="ru-RU", accept_downloads=True)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                def log_in(tab, name):
                    tab.goto(self.live_server_url+reverse("login"))
                    tab.locator("[name=username]").fill(name)
                    tab.locator("[name=password]").fill("V24-browser-secret!")
                    tab.locator("button[type=submit]").click()
                log_in(page,"chief-v24")
                page.locator(".side-nav").get_by_role("link",name="Аналитика",exact=True).click()
                expect(page.get_by_role("heading",name="Аналитика",exact=True)).to_be_visible()
                expect(page.locator(".analytics-kpi").first.locator("strong")).to_have_text("10")
                page.get_by_role("link",name="7 дней",exact=True).click()
                expect(page.locator(".analytics-kpi").first.locator("strong")).to_have_text("7")
                with page.expect_download() as downloaded:
                    page.get_by_role("link",name="Скачать CSV").click()
                self.assertTrue(downloaded.value.suggested_filename.endswith(".csv"))
                self.assertNotIn("PRIVATE", open(downloaded.value.path(),encoding="utf-8-sig").read())
                page.locator("select[name=service]").select_option("bowling")
                page.get_by_role("button",name="Показать",exact=True).click()
                expect(page.locator(".analytics-kpi").first.locator("strong")).to_have_text("0")
                page.locator("select[name=service]").select_option("")
                page.get_by_role("button",name="Показать",exact=True).click()
                screenshot_dir = os.getenv("MULLER_V24_SCREENSHOTS")
                if screenshot_dir:
                    page.screenshot(path=os.path.join(screenshot_dir,"analytics-desktop.png"),full_page=True)
                page.set_viewport_size({"width":390,"height":844})
                expect(page.get_by_role("heading",name="Аналитика",exact=True)).to_be_visible()
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"))
                if screenshot_dir:
                    page.screenshot(path=os.path.join(screenshot_dir,"analytics-mobile.png"),full_page=True)
                admin = browser.new_page()
                log_in(admin,"admin-v24")
                expect(admin.locator(".side-nav")).not_to_contain_text("Аналитика")
                self.assertEqual(admin.goto(self.live_server_url+reverse("analytics")).status,403)
                self.assertEqual(errors,[])
            finally:
                browser.close()
