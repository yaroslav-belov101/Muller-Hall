"""Mobile guest acceptance (requires Chromium)."""
import os
from datetime import time, timedelta
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from operations.models import GuestRequest, HallTable, WaitlistEntry
from operations.tests import PLAIN_STATIC


@override_settings(STORAGES=PLAIN_STATIC, REQUEST_NOTIFICATION_EMAIL="", GUEST_MAIL_ENABLED=False)
class GuestExperienceBrowserTests(StaticLiveServerTestCase):
    def setUp(self):
        cache.clear()
        HallTable.objects.update(online_service="")
        table, _ = HallTable.objects.get_or_create(label="40")
        table.online_service, table.seats = "table", 4
        table.save()
        self.day = timezone.localdate() + timedelta(days=2)
        if self.day.weekday() == 0:
            self.day += timedelta(days=1)
        self.blocker = GuestRequest.objects.create(name="PRIVATE", phone="+79001111111", service="table",
            visit_date=self.day, visit_time=time(19), duration_minutes=120, guests=2, table=table, status="confirmed")

    def test_waitlist_and_move_on_mobile(self):
        from playwright.sync_api import sync_playwright, expect
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv("MULLER_CHROMIUM_PATH") or None,
                args=["--no-sandbox", "--disable-dev-shm-usage"])
            try:
                page = browser.new_page(viewport={"width":390, "height":844}, is_mobile=True, has_touch=True, locale="ru-RU")
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.route("https://fonts.googleapis.com/**", lambda route: route.abort())
                page.goto(self.live_server_url+reverse("home"))
                page.locator(".mobile-cta a[href='#booking']").click()
                page.locator("#booking-next").click()
                page.locator("#booking-form input[name=date]").fill(self.day.isoformat())
                expect(page.locator(".wizard-slot[data-time='19:00']")).to_be_disabled()
                page.locator("#booking-wait-time").select_option("19:00")
                expect(page.locator("#booking-next")).to_have_text("В лист ожидания →")
                expect(page.locator("#booking-alternatives")).to_be_visible()
                page.locator("#booking-next").click()
                page.locator("#booking-form input[name=name]").fill("Тест v34")
                page.locator("#booking-form input[name=phone]").fill("+79001112233")
                page.locator("#booking-form input[name=consent]").check()
                page.locator("#booking-submit").click()
                expect(page.locator("#success-title")).to_have_text("Вы в листе ожидания")
                page.locator("#booking-status-link").click()
                expect(page.locator(".status-badge")).to_have_text("Ожидаем свободное место")
                self.blocker.status = "cancelled"
                # Playwright owns the event loop in this thread. Run the fixture update synchronously elsewhere.
                from concurrent.futures import ThreadPoolExecutor
                from django.db import connections
                def release_slot():
                    try:
                        self.blocker.save(update_fields=["status"])
                    finally:
                        connections.close_all()
                with ThreadPoolExecutor(max_workers=1) as pool:
                    pool.submit(release_slot).result()
                page.get_by_role("link", name="Проверить доступность", exact=True).click()
                expect(page.locator(".status-badge")).to_have_text("Время доступно")
                page.get_by_role("button", name="Отправить заявку", exact=True).click()
                expect(page.locator(".status-badge")).to_have_text("Новая")
                page.locator("#move-details summary").click()
                expect(page.locator("#move-options .wizard-slot").first).to_be_visible()
                page.locator("#move-options").get_by_role("button", name="16:00", exact=True).click()
                page.locator("#move-form button[type=submit]").click()
                expect(page.locator(".booking-summary")).to_contain_text("16:00")
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth+1"))
                self.assertEqual(errors, [])
            finally:
                browser.close()
        entry = WaitlistEntry.objects.get()
        self.assertEqual(entry.status, "converted")
        self.assertEqual(entry.booking.visit_time, time(16))
