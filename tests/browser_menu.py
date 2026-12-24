"""Проверка редактора меню и публичного меню в Chromium."""
import os
from io import BytesIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from PIL import Image

from operations.models import MenuGroup, MenuItem, MenuSection
from operations.tests import PLAIN_STATIC


@override_settings(STORAGES=PLAIN_STATIC)
class MenuBrowserTests(StaticLiveServerTestCase):
    def setUp(self):
        admin = get_user_model().objects.create_user(username="menu-admin", password="browser-menu-only", is_staff=True)
        admin.groups.add(Group.objects.get(name="Главный администратор"))
        group, _ = MenuGroup.objects.get_or_create(anchor="browser-menu", defaults={"title": "Проверка меню"})
        self.section, _ = MenuSection.objects.get_or_create(anchor="browser-category", defaults={
            "group": group, "title": "Проверка категории"})

    def test_staff_edit_upload_stop_and_mobile_search(self):
        from playwright.sync_api import sync_playwright, expect
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv("MULLER_CHROMIUM_PATH") or None,
                args=["--no-sandbox", "--disable-dev-shm-usage"])
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 900}, locale="ru-RU")
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.route("https://fonts.googleapis.com/**", lambda route: route.abort())
                page.goto(self.live_server_url + reverse("login"))
                page.locator("[name=username]").fill("menu-admin")
                page.locator("[name=password]").fill("browser-menu-only")
                page.locator("button[type=submit]").click()
                expect(page.locator("#find-section")).to_be_visible()
                page.keyboard.press("Control+k")
                expect(page.locator("#find-section")).to_be_focused()
                page.keyboard.type("xyz")
                expect(page.locator("#staff-navigation a:visible")).to_have_count(0)
                page.keyboard.press("Escape")
                page.get_by_role("link", name="Меню и стоп-лист").click()
                expect(page.get_by_role("heading", name="Меню и стоп-лист")).to_be_visible()
                page.get_by_role("link", name="+ Добавить блюдо").click()
                page.locator("select[name=section]").select_option(str(self.section.pk))
                page.locator("input[name=name]").fill("Блюдо для браузерной проверки")
                page.locator("textarea[name=description]").fill("Картофель и зелень")
                page.locator("input[name=weight]").fill("250 г")
                page.locator("input[name=price]").fill("475.50")
                photo = BytesIO()
                Image.new("RGB", (380, 240), "#c99463").save(photo, "JPEG")
                page.locator("input[name=photo_upload]").set_input_files({
                    "name": "photo.jpg", "mimeType": "image/jpeg", "buffer": photo.getvalue()})
                page.get_by_role("button", name="Сохранить", exact=True).click()
                expect(page.get_by_role("heading", name="Меню и стоп-лист")).to_be_visible()
                page.locator("input[name=q]").fill("БЛЮДО ДЛЯ БРАУЗЕРНОЙ ПРОВЕРКИ")
                page.get_by_role("button", name="Найти", exact=True).click()
                row = page.locator(".menu-admin-item").filter(has_text="Блюдо для браузерной проверки")
                expect(row).to_have_count(1)
                expect(row.locator(".menu-admin-price")).to_contain_text("475")
                expect(row.locator("img")).to_be_visible()
                page.wait_for_function("document.querySelector('.menu-admin-item img')?.naturalWidth > 0")
                if os.getenv("MULLER_MENU_SCREENSHOTS"):
                    page.screenshot(path=os.path.join(os.environ["MULLER_MENU_SCREENSHOTS"], "v22-staff.png"))
                row.get_by_role("button", name="В стоп", exact=True).click()
                expect(row.locator(".menu-state")).to_have_text("Стоп-лист")
                guest = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, locale="ru-RU")
                guest.on("pageerror", lambda e: errors.append(str(e)))
                guest.route("https://fonts.googleapis.com/**", lambda route: route.abort())
                guest.goto(self.live_server_url + reverse("menu"))
                guest.locator("#menu-search").fill("БЛЮДО ДЛЯ БРАУЗЕРНОЙ ПРОВЕРКИ")
                dish = guest.locator(".menu-item:not([hidden])")
                expect(dish).to_have_count(1)
                expect(dish).to_contain_text("Временно нет в наличии")
                expect(dish.locator("img")).to_be_visible()
                dish.locator("img").scroll_into_view_if_needed()
                guest.wait_for_function("document.querySelector('.menu-item:not([hidden]) img')?.naturalWidth > 0")
                guest.locator("#menu-available").check()
                expect(guest.locator("#menu-empty")).to_be_visible()
                guest.locator("#menu-available").uncheck()
                if os.getenv("MULLER_MENU_SCREENSHOTS"):
                    guest.screenshot(path=os.path.join(os.environ["MULLER_MENU_SCREENSHOTS"], "v22-guest-mobile.png"))
                row.get_by_role("button", name="Вернуть", exact=True).click()
                expect(row.locator(".menu-state")).to_have_text("В меню")
                guest.reload()
                guest.locator("#menu-search").fill("Блюдо для браузерной проверки")
                guest.locator("#menu-available").check()
                expect(guest.locator(".menu-item:not([hidden])")).to_have_count(1)
                expect(guest.locator(".menu-item:not([hidden])")).not_to_contain_text("Временно нет в наличии")
                self.assertLessEqual(guest.evaluate("document.documentElement.scrollWidth"), 391)
                # Операторские элементы не выходят за пределы мобильной страницы.
                page.set_viewport_size({"width": 390, "height": 844})
                expect(row).to_be_visible()
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 391)
                if os.getenv("MULLER_MENU_SCREENSHOTS"):
                    page.screenshot(path=os.path.join(os.environ["MULLER_MENU_SCREENSHOTS"], "v22-staff-mobile.png"))
                self.assertEqual(errors, [])
            finally:
                browser.close()
        dish = MenuItem.objects.get(name="Блюдо для браузерной проверки")
        self.assertFalse(dish.is_stopped)
        self.assertTrue(dish.photo_hash)
