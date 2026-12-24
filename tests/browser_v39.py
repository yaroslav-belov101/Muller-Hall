"""Browser acceptance for v39; run with installed Playwright Chromium."""
import os
from datetime import timedelta
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from operations.booking import business_date
from operations.models import GuestRequest, HallOccupancy, HallTable
from operations.tests import PLAIN_STATIC


@override_settings(STORAGES=PLAIN_STATIC, REQUEST_NOTIFICATION_EMAIL="", GUEST_MAIL_ENABLED=False)
class HallExperienceBrowserTests(StaticLiveServerTestCase):
    def test_mobile_search_zoom_and_connection_recovery(self):
        from playwright.sync_api import sync_playwright, expect
        user = get_user_model().objects.create_user(username="hall-v39", password="browser-only-pass", is_staff=True)
        user.groups.add(Group.objects.get(name="Администратор"))
        table, _ = HallTable.objects.get_or_create(label="40")
        item = GuestRequest.objects.create(name="Test guest", phone="+79000000000", service="table",
            visit_date=business_date(), visit_time=timezone.localtime().time().replace(second=0,microsecond=0),
            table=table, status="confirmed", shift_state="seated", guests=2)
        HallOccupancy.objects.create(request=item, table=table, table_label=table.label, service="table",
            business_day=item.visit_date, started_at=timezone.now()-timedelta(minutes=13))
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv("MULLER_CHROMIUM_PATH") or None,
                args=["--no-sandbox", "--disable-dev-shm-usage"])
            try:
                page = browser.new_page(viewport={"width":390,"height":844})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(self.live_server_url+reverse("login"))
                page.locator("[name=username]").fill("hall-v39")
                page.locator("[name=password]").fill("browser-only-pass")
                page.locator("button[type=submit]").click()
                page.goto(self.live_server_url+reverse("hall"))
                expect(page.locator(".hall-canvas.cards")).to_be_visible()
                page.get_by_label("Поиск стола").fill("40")
                expect(page.locator(".hall-card")).to_have_count(1)
                expect(page.locator(".hall-card .hall-actual")).to_contain_text("13 мин")
                page.get_by_role("button", name="План", exact=True).click()
                page.get_by_role("button", name="Увеличить масштаб").click()
                expect(page.locator("#hall-zoom-value")).to_have_text("95%")
                page.get_by_role("button", name="Вместить", exact=True).click()
                expect(page.locator("#hall-zoom-value")).to_have_text("100%")
                page.get_by_role("button", name="Календарь", exact=True).click()
                page.get_by_role("button", name="Развернуть шкалу").click()
                expect(page.get_by_role("button", name="Сжать шкалу")).to_have_attribute("aria-pressed","true")
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"),391)
                route = "**"+reverse("hall_snapshot")+"*"
                page.route(route, lambda r:r.abort())
                page.get_by_role("button",name="Обновить",exact=True).click()
                expect(page.locator("#hall-live-status")).to_have_attribute("data-sync","stale")
                page.unroute(route)
                page.get_by_role("button",name="Обновить",exact=True).click()
                expect(page.locator("#hall-live-status")).to_have_attribute("data-sync","ok")
                self.assertEqual(errors,[])
            finally:
                browser.close()
