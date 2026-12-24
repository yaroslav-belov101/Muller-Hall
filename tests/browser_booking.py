"""Проверка клиентского бронирования в Chromium.

Установите playwright и Chromium; при необходимости задайте MULLER_CHROMIUM_PATH.
python manage.py test tests.browser_booking
"""
import os
from datetime import time, timedelta

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from operations.models import GuestRequest, HallTable
from operations.tests import PLAIN_STATIC


@override_settings(STORAGES=PLAIN_STATIC, REQUEST_NOTIFICATION_EMAIL="")
class BookingBrowserTests(StaticLiveServerTestCase):
    def setUp(self):
        cache.clear()
        HallTable.objects.update(online_service="")
        table, _ = HallTable.objects.get_or_create(label="40", defaults={"x": 60, "y": 20})
        table.online_service = "table"
        table.seats = 4
        table.save()
        self.day = timezone.localdate() + timedelta(days=2)
        while self.day.weekday() == 0:
            self.day += timedelta(days=1)
        GuestRequest.objects.create(service="table", name="Чужой гость", phone="+79001111111",
            visit_date=self.day, visit_time=time(19), duration_minutes=120, guests=2, table=table, status="confirmed")

    def test_mobile_wizard_and_status(self):
        from playwright.sync_api import sync_playwright, expect
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv("MULLER_CHROMIUM_PATH") or None,
                args=["--no-sandbox", "--disable-dev-shm-usage"])
            try:
                page = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                # Не зависим от доступности сторонних шрифтов во время теста.
                page.route("https://fonts.googleapis.com/**", lambda route: route.abort())
                page.goto(self.live_server_url + reverse("home"))
                page.locator(".hero__actions a:not([data-service])[href='#booking']").click()
                expect(page.locator("#booking-dialog")).to_be_visible()
                expect(page.locator(".wizard-service").first).to_be_visible()
                page.locator("#booking-next").click()
                page.locator("#booking-form input[name=date]").fill(self.day.isoformat())
                expect(page.locator(".wizard-slot[data-time='19:00']")).to_be_disabled()
                expect(page.locator(".wizard-slot[data-time='16:00']")).to_be_enabled()
                expect(page.locator("#booking-next")).to_be_disabled()
                page.locator(".wizard-slot[data-time='16:00']").click()
                expect(page.locator("#booking-next")).to_be_enabled()
                if os.getenv("MULLER_SCREENSHOT"):
                    page.screenshot(path=os.environ["MULLER_SCREENSHOT"])
                expect(page.locator("#booking-next")).to_be_in_viewport()
                page.locator("#booking-next").click()
                expect(page.locator("#booking-summary")).to_contain_text("16:00")
                page.locator("#booking-form input[name=name]").fill("Тестовый посетитель")
                page.locator("#booking-form input[name=phone]").fill("+7 (900) 000-00-00")
                page.locator("#booking-form input[name=consent]").check()
                page.locator("#booking-submit").click()
                expect(page.locator("#booking-success")).to_be_visible()
                expect(page.locator("#booking-status-link")).to_be_visible()
                page.locator("#booking-status-link").click()
                expect(page.locator(".status-badge")).to_have_text("Новая")
                expect(page.locator("body")).not_to_contain_text("Тестовый посетитель")
                self.assertEqual(errors, [])
            finally:
                browser.close()
        item = GuestRequest.objects.get(name="Тестовый посетитель")
        self.assertEqual(item.status, "new")
        self.assertEqual(item.table.label, "40")
        self.assertEqual(item.visit_time, time(16))
