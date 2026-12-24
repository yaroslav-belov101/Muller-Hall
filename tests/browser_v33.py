"""Desktop/mobile acceptance for the v33 staff workspace (requires Chromium)."""
import os
from datetime import time

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse

from operations.booking import business_date
from operations.models import GuestRequest, HallTable, MenuGroup, MenuItem, MenuSection, StaffShift
from operations.roles import ADMIN, BARTENDER, WAITER
from operations.tests import PLAIN_STATIC


@override_settings(STORAGES=PLAIN_STATIC, REQUEST_NOTIFICATION_EMAIL="")
class StaffExperienceBrowserTests(StaticLiveServerTestCase):
    def setUp(self):
        User = get_user_model()
        for username, role in (("admin-v33", ADMIN), ("waiter-v33", WAITER), ("bar-v33", BARTENDER)):
            employee = User.objects.create_user(username=username, password="V33-browser-test!", is_staff=True)
            employee.groups.add(Group.objects.get(name=role))
        self.waiter = User.objects.get(username="waiter-v33")
        StaffShift.objects.create(employee=self.waiter)
        self.t1 = HallTable.objects.create(label="v33-browser-1", kind="table", seats=4)
        self.t2 = HallTable.objects.create(label="v33-browser-2", kind="table", seats=4)
        self.booking = GuestRequest.objects.create(service="table", name="Гость скрытый v33", phone="+79001112233",
            visit_date=business_date(), visit_time=time(18), table=self.t1, status="confirmed", guests=3)
        group = MenuGroup.objects.create(title="v33 browser")
        section = MenuSection.objects.create(group=group, title="v33 напитки")
        self.item = MenuItem.objects.create(section=section, name="Кофе браузер v33", price=120)

    def test_mobile_service_stoplist_and_notices(self):
        from playwright.sync_api import sync_playwright, expect
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv("MULLER_CHROMIUM_PATH") or None,
                args=["--no-sandbox", "--disable-dev-shm-usage"])
            try:
                errors = []
                def login(username, mobile=False):
                    page = browser.new_page(viewport={"width":390, "height":844} if mobile else {"width":1366,"height":900},
                                            locale="ru-RU", is_mobile=mobile, has_touch=mobile)
                    page.route("https://fonts.googleapis.com/**", lambda route: route.abort())
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.goto(self.live_server_url + reverse("login"))
                    page.locator("[name=username]").fill(username)
                    page.locator("[name=password]").fill("V33-browser-test!")
                    page.locator("button[type=submit]").click()
                    expect(page.get_by_role("heading", name="Рабочее место", exact=True)).to_be_visible()
                    return page

                admin = login("admin-v33")
                shift_row = admin.locator(".work-shift-row").filter(has_text="waiter-v33")
                shift_row.get_by_text("Закрепить несколько столов", exact=True).click()
                shift_row.locator(f'input[type=checkbox][value="{self.t1.pk}"]').check()
                shift_row.locator(f'input[type=checkbox][value="{self.t2.pk}"]').check()
                shift_row.get_by_role("button", name="Закрепить выбранные", exact=True).click()
                expect(shift_row.locator(".work-assignment")).to_have_count(2)
                waiter = login("waiter-v33", mobile=True)
                expect(waiter.locator("body")).not_to_contain_text("Гость скрытый v33")
                card = waiter.locator(f'.work-service-card[data-booking="{self.booking.pk}"]')
                expect(card.get_by_role("button", name="Гости пришли")).to_be_visible()
                card.get_by_role("button", name="Гости пришли").click()
                expect(card.get_by_role("button", name="Счёт", exact=True)).to_be_visible()
                card.get_by_role("button", name="Счёт", exact=True).click()
                expect(card.get_by_role("button", name="Освободить стол")).to_be_visible()
                waiter.once("dialog", lambda dialog: dialog.accept())
                card.get_by_role("button", name="Освободить стол").click()
                expect(card).to_have_count(0)
                self.assertTrue(waiter.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"))
                expect(waiter.locator("#personal-notice-count")).to_have_text("1")
                waiter.get_by_role("link", name="События смены", exact=True).click()
                expect(waiter.get_by_text("Вам назначены новые столы и зоны", exact=False)).to_be_visible()
                waiter.get_by_role("button", name="Прочитано", exact=True).click()
                expect(waiter.locator("#personal-notice-count")).to_be_hidden()

                bar = login("bar-v33", mobile=True)
                bar.get_by_label("Поиск блюда").fill(self.item.name)
                bar.get_by_label("Состояние", exact=True).select_option("all")
                bar.get_by_role("button", name="Найти", exact=True).click()
                item = bar.locator(f'.work-menu-item[data-menu-id="{self.item.pk}"]')
                item.get_by_role("button", name="В стоп-лист", exact=True).click()
                expect(item.locator(".work-menu-state")).to_have_text("Стоп-лист")
                item.get_by_role("button", name="Вернуть в меню").click()
                expect(item.locator(".work-menu-state")).to_have_text("В наличии")
                self.assertTrue(bar.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"))
                self.assertEqual(errors, [])
            finally:
                browser.close()
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "completed")
        self.item.refresh_from_db()
        self.assertFalse(self.item.is_stopped)
