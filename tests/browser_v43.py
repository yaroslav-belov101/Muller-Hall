"""Mobile portion stock and bulk-menu acceptance, run with Chromium in browser CI."""
import os
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from operations.models import MenuGroup,MenuItem,MenuSection
from operations.roles import ADMIN,BARTENDER
from operations.tests import PLAIN_STATIC


@override_settings(STORAGES=PLAIN_STATIC)
class MenuOperationsBrowserTests(StaticLiveServerTestCase):
    def test_mobile_stock_and_bulk_stop(self):
        from playwright.sync_api import sync_playwright,expect
        users=[]
        for username,role in (("admin-v43-browser",ADMIN),("bar-v43-browser",BARTENDER)):
            actor=get_user_model().objects.create_user(username=username,password="V43-test-pass!",is_staff=True)
            actor.groups.add(Group.objects.get(name=role))
            users.append(actor)
        section=MenuSection.objects.create(group=MenuGroup.objects.create(title="Test v43"),title="Browser")
        a=MenuItem.objects.create(section=section,name="Browser V43 A")
        b=MenuItem.objects.create(section=section,name="Browser V43 B")
        with sync_playwright() as p:
            browser=p.chromium.launch(executable_path=os.getenv("MULLER_CHROMIUM_PATH") or None,args=["--no-sandbox","--disable-dev-shm-usage"])
            try:
                errors=[]
                def login(actor):
                    page=browser.new_page(viewport={"width":390,"height":844},locale="ru-RU")
                    page.on("pageerror",lambda e: errors.append(str(e)))
                    page.goto(self.live_server_url+reverse("login"))
                    page.locator("[name=username]").fill(actor.username)
                    page.locator("[name=password]").fill("V43-test-pass!")
                    page.locator("button[type=submit]").click()
                    return page
                manager=login(users[0])
                manager.goto(self.live_server_url+reverse("staff_menu_stock",args=[a.pk]))
                manager.locator("input[name=quantity]").fill("4")
                manager.locator("input[name=threshold]").fill("2")
                manager.get_by_role("button",name="Включить учёт").click()
                expect(manager.locator(".menu-metric").first).to_contain_text("4")
                bar=login(users[1])
                bar.goto(self.live_server_url+reverse("staff_menu_stock",args=[a.pk]))
                bar.locator("select[name=action]").select_option("consume")
                bar.locator("input[name=quantity]").fill("4")
                bar.get_by_role("button",name="Провести операцию").click()
                expect(bar.locator(".stock-empty")).to_contain_text("Нулевой остаток")
                self.assertLessEqual(bar.evaluate("document.documentElement.scrollWidth"),391)
                bar.goto(self.live_server_url+reverse("workspace")+"?menu_status=all&q=Browser+V43")
                expect(bar.locator(".work-menu-item")).to_have_count(2)
                bar.get_by_role("button",name="Выбрать все на странице").click()
                expect(bar.locator("[data-selection-count]")).to_contain_text("2 из 2")
                bar.locator("#menu-bulk select[name=action]").select_option("stop")
                bar.locator("#menu-bulk input[name=confirm_bulk]").check()
                bar.get_by_role("button",name="Применить к выбранным").click()
                self.assertLessEqual(bar.evaluate("document.documentElement.scrollWidth"),391)
                guest=browser.new_page()
                guest.goto(self.live_server_url+reverse("menu"))
                expect(guest.locator(".menu-item").filter(has_text="Browser V43 A")).to_contain_text("Временно нет в наличии")
                self.assertEqual(errors,[])
            finally:
                browser.close()
        a.refresh_from_db();b.refresh_from_db()
        self.assertTrue(a.is_stopped and b.is_stopped)
