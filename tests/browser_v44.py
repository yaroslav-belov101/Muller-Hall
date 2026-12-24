"""Mobile waiter-to-bar order workflow; run in Chromium browser CI."""
import os
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from operations.booking import business_date
from operations.models import (GuestRequest, HallTable, StaffShift, ShiftTable,
                               MenuGroup, MenuSection, MenuItem, ServiceOrder)
from operations.roles import WAITER, BARTENDER
from operations.tests import PLAIN_STATIC


@override_settings(STORAGES=PLAIN_STATIC)
class ServiceOrderBrowserTests(StaticLiveServerTestCase):
    def test_mobile_order_to_queue_and_close(self):
        from playwright.sync_api import sync_playwright, expect
        def user(name, role):
            actor = get_user_model().objects.create_user(
                username=name, password="V44-test-pass!", is_staff=True)
            actor.groups.add(Group.objects.get(name=role))
            return actor
        waiter, bar = user("waiter-v44-browser", WAITER), user("bar-v44-browser", BARTENDER)
        table = HallTable.objects.create(label="V44 Browser", kind="table", seats=4)
        visit = GuestRequest.objects.create(name="PRIVATE_BROWSER_44", phone="+79001112233",
            service="table", visit_date=business_date(), guests=3, status="confirmed",
            shift_state="seated", table=table)
        ShiftTable.objects.create(shift=StaffShift.objects.create(employee=waiter), table=table)
        section = MenuSection.objects.create(group=MenuGroup.objects.create(title="V44 Group"), title="Browser")
        dish = MenuItem.objects.create(section=section, name="Browser Dish 44",
            price=Decimal("10.01"), stock_quantity=3, stock_threshold=1)
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv("MULLER_CHROMIUM_PATH") or None,
                args=["--no-sandbox", "--disable-dev-shm-usage"])
            try:
                errors = []
                def login(actor):
                    page = browser.new_page(viewport={"width":390,"height":844}, locale="ru-RU")
                    page.on("pageerror", lambda exc: errors.append(str(exc)))
                    page.goto(self.live_server_url+reverse("login"))
                    page.locator("[name=username]").fill(actor.username)
                    page.locator("[name=password]").fill("V44-test-pass!")
                    page.locator("button[type=submit]").click()
                    return page
                w = login(waiter)
                w.goto(self.live_server_url+reverse("visit_order",args=[visit.pk]))
                w.get_by_role("button", name="Открыть заказ").click()
                w.locator("select[name=item]").select_option(str(dish.pk))
                w.locator("input[name=quantity]").fill("2")
                w.get_by_role("button", name="Добавить в черновик").click()
                w.get_by_role("button", name="Отправить черновики").click()
                expect(w.locator("body")).not_to_contain_text("PRIVATE_BROWSER_44")
                self.assertLessEqual(w.evaluate("document.documentElement.scrollWidth"),391)
                b = login(bar)
                b.goto(self.live_server_url+reverse("order_queue"))
                row = b.locator("article[data-line]").filter(has_text=dish.name)
                expect(row).to_have_count(1)
                row.get_by_role("button", name="Начать приготовление").click()
                row.get_by_role("button", name="Отметить готовым").click()
                expect(b.locator("body")).not_to_contain_text("PRIVATE_BROWSER_44")
                self.assertLessEqual(b.evaluate("document.documentElement.scrollWidth"),391)
                w.reload()
                w.get_by_role("button", name="Подано", exact=True).click()
                w.locator("form").filter(has=w.get_by_role("button", name="Закрыть заказ")).locator("input[name=confirm]").check()
                w.get_by_role("button", name="Закрыть заказ").click()
                expect(w.locator(".order-status.order-closed")).to_contain_text("Завершён")
                self.assertEqual(errors,[])
            finally:
                browser.close()
        dish.refresh_from_db()
        self.assertEqual(dish.stock_quantity,1)
        self.assertEqual(ServiceOrder.objects.get(visit=visit).state,"closed")
