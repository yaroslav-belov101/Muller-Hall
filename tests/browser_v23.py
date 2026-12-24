"""Chromium: CRM, должности и отмена по ссылке."""
import os
from datetime import time, timedelta
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from operations.booking import business_date
from operations.models import BookingNotice, GuestRequest, HallTable, StaffShift, ShiftTable
from operations.roles import CHIEF, WAITER
from operations.tests import PLAIN_STATIC
from operations.views import status_url


@override_settings(STORAGES=PLAIN_STATIC, REQUEST_NOTIFICATION_EMAIL="")
class V23BrowserTests(StaticLiveServerTestCase):
    def setUp(self):
        User = get_user_model()
        for username, role in (("chief-v23", CHIEF), ("waiter-v23", WAITER)):
            user = User.objects.create_user(username=username, password="V23-test-password!", is_staff=True)
            user.groups.add(Group.objects.get(name=role))
        table, _ = HallTable.objects.get_or_create(label="40", defaults={"x": 60, "y": 20})
        shift = StaffShift.objects.create(employee=User.objects.get(username="waiter-v23"))
        ShiftTable.objects.create(shift=shift, table=table)
        self.today = GuestRequest.objects.create(service="table", name="Имя скрытого гостя", phone="+79001112233",
            visit_date=business_date(), visit_time=time(18), table=table, status="confirmed", staff_note="Скрытая заметка")
        day = timezone.localdate() + timedelta(days=2)
        while day.weekday() == 0:
            day += timedelta(days=1)
        self.future = GuestRequest.objects.create(service="table", name="Имя скрытого гостя", phone="8 900 111 22 33",
            visit_date=day, visit_time=time(20), table=table, status="confirmed", consent_at=timezone.now())
        self.guest_url = status_url(self.future)
        BookingNotice.objects.create(request=self.future, kind="new")

    def test_staff_crm_waiter_and_guest_cancel(self):
        from playwright.sync_api import sync_playwright, expect
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv("MULLER_CHROMIUM_PATH") or None,
                args=["--no-sandbox", "--disable-dev-shm-usage"])
            try:
                page = browser.new_page(viewport={"width":1440,"height":900}, locale="ru-RU")
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                def login(tab, username):
                    tab.goto(self.live_server_url + reverse("login"))
                    tab.locator("[name=username]").fill(username)
                    tab.locator("[name=password]").fill("V23-test-password!")
                    tab.locator("button[type=submit]").click()
                login(page, "chief-v23")
                page.get_by_role("link", name="Гости и CRM").click()
                expect(page.get_by_role("heading", name="Гости и CRM")).to_be_visible()
                page.locator("input[name=q]").fill("89001112233")
                page.get_by_role("button", name="Найти", exact=True).click()
                expect(page.locator(".crm-row")).to_have_count(1)
                page.get_by_role("link", name="Карточка", exact=True).click()
                expect(page.locator(".crm-history-row")).to_have_count(2)
                page.locator("textarea[name=note]").fill("Предпочитает столик у окна.")
                page.locator("input[name=favorite]").check()
                page.get_by_role("button", name="Сохранить карточку").click()
                expect(page.locator("textarea[name=note]")).to_have_value("Предпочитает столик у окна.")
                if os.getenv("MULLER_V23_SCREENSHOTS"):
                    page.screenshot(path=os.path.join(os.environ["MULLER_V23_SCREENSHOTS"], "v23-crm.png"))
                page.get_by_role("link", name="Сотрудники", exact=True).click()
                expect(page.get_by_role("heading", name="Сотрудники")).to_be_visible()
                page.get_by_role("link", name="+ Сотрудник").click()
                page.locator("input[name=username]").fill("bar-new")
                page.locator("input[name=first_name]").fill("Бармен")
                page.locator("select[name=role]").select_option("Бармен")
                page.locator("input[name=password1]").fill("V23-new-password-77!")
                page.locator("input[name=password2]").fill("V23-new-password-77!")
                page.get_by_role("button", name="Сохранить", exact=True).click()
                expect(page.get_by_text("bar-new", exact=True)).to_be_visible()
                waiter = browser.new_page(viewport={"width":390,"height":844}, locale="ru-RU")
                waiter.on("pageerror", lambda e: errors.append(str(e)))
                login(waiter, "waiter-v23")
                expect(waiter.get_by_role("heading", name="Рабочее место")).to_be_visible()
                expect(waiter.get_by_role("heading", name="Мои столы и зоны")).to_be_visible()
                waiter.get_by_role("link", name="Открыть схему зала").click()
                expect(waiter.get_by_role("heading", name="Схема зала")).to_be_visible()
                expect(waiter.locator("body")).not_to_contain_text("Имя скрытого гостя")
                expect(waiter.locator(".side-nav")).not_to_contain_text("Гости и CRM")
                waiter.get_by_role("button", name="Список", exact=True).click()
                # Selecting a table in the list reveals shift actions, but no private booking details.
                assigned = waiter.locator(".hall-canvas .hall-card.my-table").filter(has_text="40")
                expect(assigned).to_have_count(1)
                assigned.click()
                expect(waiter.get_by_role("button", name="Пришли", exact=True)).to_be_visible()
                expect(waiter.get_by_role("link", name="Все сведения")).to_have_count(0)
                waiter.get_by_role("button", name="Пришли", exact=True).click()
                expect(waiter.get_by_role("button", name="Счёт", exact=True)).to_be_visible()
                waiter.get_by_role("button", name="Счёт", exact=True).click()
                expect(waiter.get_by_role("button", name="Свободен", exact=True)).to_be_visible()
                if os.getenv("MULLER_V23_SCREENSHOTS"):
                    waiter.screenshot(path=os.path.join(os.environ["MULLER_V23_SCREENSHOTS"], "v23-waiter.png"))
                guest = browser.new_page(viewport={"width":390,"height":844}, locale="ru-RU")
                guest.goto(self.live_server_url + self.guest_url)
                guest.locator("[name=confirm]").check()
                guest.get_by_role("button", name="Отменить заявку", exact=True).click()
                expect(guest.locator(".status-badge")).to_have_text("Отменена")
                page.get_by_role("link", name="Уведомления").click()
                expect(page.get_by_text("Гость отменил заявку", exact=True)).to_be_visible()
                if os.getenv("MULLER_V23_SCREENSHOTS"):
                    page.screenshot(path=os.path.join(os.environ["MULLER_V23_SCREENSHOTS"], "v23-notices.png"))
                self.assertEqual(errors, [])
            finally:
                browser.close()
        self.today.refresh_from_db()
        self.future.refresh_from_db()
        self.assertEqual(self.today.shift_state, "bill")
        self.assertEqual(self.future.status, "cancelled")
