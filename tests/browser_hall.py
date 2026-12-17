"""Опциональная проверка календаря в Chromium.

pip install playwright && python -m playwright install chromium
python manage.py test tests.browser_hall
Для установленного Chromium: MULLER_CHROMIUM_PATH=/path/to/chromium ...
"""
import os
import re
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from operations.models import GuestRequest, HallTable


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}, REQUEST_NOTIFICATION_EMAIL="")
class HallBrowserTests(StaticLiveServerTestCase):
    def setUp(self):
        User = get_user_model()
        user = User.objects.create_user(username="browser-staff", password="browser-only-pass", is_staff=True)
        user.groups.add(Group.objects.get(name="Администратор"))
        self.day = timezone.localdate() + timedelta(days=2)
        self.booked, _ = HallTable.objects.get_or_create(label="40", defaults={"x": 60, "y": 20})
        self.free, _ = HallTable.objects.get_or_create(label="41", defaults={"x": 195, "y": 20})
        for table in (self.booked, self.free):
            table.seats = 6
            table.save(update_fields=["seats"])
        self.make_booking(self.booked, "Гость 1")

    def make_booking(self, table, name, time="19:00"):
        return GuestRequest.objects.create(service="table", name=name, phone="+79000000000",
            visit_date=self.day, visit_time=time, duration_minutes=120, guests=2, table=table, status="confirmed")

    def test_calendar_search_refresh_and_prefill(self):
        from playwright.sync_api import sync_playwright, expect
        with sync_playwright() as p:
            browser = p.chromium.launch(
                executable_path=os.getenv("MULLER_CHROMIUM_PATH") or None,
                args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 1000})
                errors = []
                page.clock.install()
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(self.live_server_url + reverse("login"))
                page.locator("[name=username]").fill("browser-staff")
                page.locator("[name=password]").fill("browser-only-pass")
                page.locator("button[type=submit]").click()
                url = self.live_server_url + reverse("hall") + "?date=" + self.day.isoformat()
                page.goto(url)
                page.get_by_role("button", name="Календарь", exact=True).click()
                expect(page.locator(".timeline-booking").filter(has_text="Гость 1")).to_be_visible()
                page.get_by_label("Начало интервала", exact=True).fill("18:00")
                page.get_by_label("Продолжительность", exact=True).select_option("120")
                page.get_by_role("spinbutton", name="Число гостей", exact=True).fill("4")
                page.get_by_role("button", name="Подобрать стол").click()
                busy_row = page.locator(".timeline-row").filter(has=page.locator(".timeline-table b", has_text="40"))
                free_row = page.locator(".timeline-row").filter(has=page.locator(".timeline-table b", has_text="41"))
                expect(busy_row).to_have_class(re.compile(r"is-dim"))
                expect(free_row).to_have_class(re.compile(r"is-fit"))
                # Фоновое обновление получает новую запись без навигации.
                csrf = next(c["value"] for c in page.context.cookies() if c["name"] == "csrftoken")
                response = page.request.post(self.live_server_url + reverse("request_new"), form={
                    "csrfmiddlewaretoken": csrf, "service": "table", "name": "Новый гость",
                    "phone": "+79000000000", "visit_date": self.day.isoformat(), "visit_time": "22:00",
                    "duration_minutes": "120", "guests": "2", "table": str(self.free.pk),
                }, max_redirects=0)
                self.assertEqual(response.status, 302)
                before = page.url
                page.get_by_role("button", name="Обновить", exact=True).click()
                expect(page.locator(".timeline-booking").filter(has_text="Новый гость")).to_be_visible()
                self.assertEqual(page.url, before)
                # Второй снимок приходит по таймеру даже при активном подборе.
                response = page.request.post(self.live_server_url + reverse("request_new"), form={
                    "csrfmiddlewaretoken": csrf, "service": "table", "name": "Автоматическое обновление",
                    "phone": "+79000000000", "visit_date": self.day.isoformat(), "visit_time": "00:00",
                    "duration_minutes": "60", "guests": "2", "table": str(self.free.pk),
                }, max_redirects=0)
                self.assertEqual(response.status, 302)
                page.clock.fast_forward(31000)
                expect(page.locator(".timeline-booking").filter(has_text="Автоматическое обновление")).to_be_visible()
                self.assertEqual(page.url, before)
                screenshots = os.getenv("MULLER_BROWSER_ARTIFACTS")
                if screenshots:
                    page.screenshot(path=os.path.join(screenshots, "hall-desktop.png"))
                # Мобильный режим: горизонтальное переполнение внутри календаря, а не всего документа.
                page.set_viewport_size({"width": 390, "height": 844})
                expect(page.locator(".hall-scroll")).to_be_visible()
                self.assertTrue(page.locator(".hall-scroll").evaluate("(e) => e.scrollWidth > e.clientWidth"))
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 391)
                if screenshots:
                    page.screenshot(path=os.path.join(screenshots, "hall-mobile.png"))
                # Выбор свободного интервала заполняет форму.
                free_row.locator(".timeline-table").click()
                page.get_by_role("button", name="+ Создать бронь", exact=True).click()
                expect(page.locator("[name=guests]")).to_have_value("4")
                expect(page.locator("[name=duration_minutes]")).to_have_value("120")
                expect(page.locator("[name=visit_time]")).to_have_value("18:00")
                self.assertIn("free=1", page.url)
                self.assertFalse(errors, errors)
            finally:
                browser.close()
