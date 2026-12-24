"""Mobile guest acceptance against a real Django server. No external delivery."""
from datetime import timedelta
import os
from unittest.mock import patch
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.core.cache import cache
from django.utils import timezone
from operations.models import HallTable, MemberVisit, MenuGroup, MenuSection, MenuItem
from operations.tests import PLAIN_STATIC


@override_settings(STORAGES=PLAIN_STATIC, REQUEST_NOTIFICATION_EMAIL="")
class MemberBrowserTests(StaticLiveServerTestCase):
    @patch("operations.member_auth.deliver")
    def test_mobile_member(self, delivery):
        from playwright.sync_api import sync_playwright, expect
        cache.clear()
        group = MenuGroup.objects.create(title="Тестовое меню")
        section = MenuSection.objects.create(group=group, title="Десерты")
        item = MenuItem.objects.create(section=section, name="Штрудель", price=350)
        HallTable.objects.create(label="A14", online_service="table", seats=5)
        day = timezone.localdate() + timedelta(days=2)
        if day.weekday() == 0:
            day += timedelta(days=1)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.getenv("MULLER_CHROMIUM_PATH") or None,
                args=["--no-sandbox", "--disable-dev-shm-usage"])
            try:
                p = browser.new_page(viewport={"width":390, "height":844}, is_mobile=True, has_touch=True)
                p.set_default_timeout(6500)
                p.route("https://fonts.googleapis.com/**", lambda route: route.abort())
                errors = []
                p.on("pageerror", lambda e: errors.append(str(e)))
                p.goto(self.live_server_url + "/my/")
                p.fill("[name=identity]", "mobile@example.org")
                p.check("[name=consent]")
                p.click("[value=send]")
                p.wait_for_selector("[name=code]")
                p.fill("[name=code]", delivery.call_args.args[1])
                p.click("[value=verify]")
                p.click(".bottom [href='/my/more/']")
                p.click(".directory [href='/my/profile/']")
                p.fill("[name=name]", "Елена")
                p.fill("[name=phone]", "+79001112233")
                p.click("[value=profile]")
                expect(p.locator("#id_name")).to_have_value("Елена")
                self.assertLessEqual(p.evaluate("document.documentElement.scrollWidth"), 391)
                p.goto(self.live_server_url + "/menu/")
                p.check("#menu-favorites")
                expect(p.locator("#menu-empty")).to_be_visible()
                p.click(".reset-menu")
                p.click(f"#dish-{item.pk} [value=favorite]")
                p.check("#menu-favorites")
                expect(p.locator(".menu-item:not([hidden])")).to_have_count(1)
                p.click(f"#dish-{item.pk} [value=add]")
                p.goto(self.live_server_url + "/my/#cart")
                p.click("#cart [value=more]")
                expect(p.locator("#cart")).to_contain_text("2 ×")
                p.click("#cart [value=less]")
                expect(p.locator("#cart")).to_contain_text("1 ×")
                p.goto(self.live_server_url + "/")
                p.click(".experience-card--bowling [data-service=bowling]")
                expect(p.locator("input[name=service][value=bowling]")).to_be_checked()
                p.keyboard.press("Escape")
                p.goto(self.live_server_url + "/?repeat=table&people=3&duration=120#booking")
                p.click("#booking-next")
                p.fill("#booking-form input[name=date]", day.isoformat())
                p.click(".wizard-slot[data-time='16:00']")
                p.click("#booking-next")
                p.select_option("[name=place]", "A14")
                expect(p.locator("#booking-form [name=name]")).to_have_value("Елена")
                p.check("#booking-form [name=consent]")
                p.click("#booking-submit")
                p.click("#booking-success a[href='/my/']")
                expect(p.locator(".screens")).to_contain_text("A14")
                expect(p.locator(".screens")).to_contain_text("Штрудель")
                self.assertEqual(errors, [])
            finally:
                browser.close()
        self.assertEqual(MemberVisit.objects.get().visit.guests, 3)

    @patch("operations.member_auth.deliver")
    def test_account_navigation(self, delivery):
        from playwright.sync_api import sync_playwright, expect
        cache.clear()
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.getenv("MULLER_CHROMIUM_PATH") or None,
                                         args=["--no-sandbox", "--disable-dev-shm-usage"])
            try:
                page = browser.new_page(viewport={"width":390, "height":844}, locale="ru-RU")
                page.set_default_timeout(6000)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(self.live_server_url + "/my/")
                page.fill("[name=identity]", "account@example.test")
                page.check("[name=consent]")
                page.click("[value=send]")
                page.wait_for_selector("[name=code]")
                page.fill("[name=code]", delivery.call_args.args[1])
                page.click("[value=verify]")
                page.click(".bottom [href='/my/more/']")
                page.click(".directory [href='/my/profile/']")
                page.set_input_files("#id_photo", "static/photos/club-192.png")
                expect(page.locator("#avatar-preview")).to_be_visible()
                page.fill("[name=name]", "Елена")
                page.fill("[name=wishes]", "У окна")
                page.click("[value=profile]")
                expect(page.locator("#profile")).to_be_visible()
                expect(page.locator("[name=wishes]")).to_have_value("У окна")
                expect(page.locator("#id_clear_photo")).to_be_visible()
                page.check("#id_clear_photo")
                expect(page.locator("#avatar-preview")).to_be_hidden()
                page.click("[value=profile]")
                expect(page.locator("#avatar-letter")).to_be_visible()
                page.click(".bottom [href='/my/more/']")
                page.click(".directory [href='/my/favorites/']")
                expect(page.locator("[data-page=favorites]")).to_be_visible()
                page.go_back()
                expect(page.locator(".directory")).to_be_visible()
                for width in [390, 320, 1280]:
                    page.set_viewport_size({"width":width, "height":844})
                    for key in ["bookings","profile","club","cart","menu","hall","settings","home","friends","notifications","events","offers","entertainment","orders","support","certificates","favorites","reviews","more"]:
                        page.goto(self.live_server_url+("/my/" if key=="home" else f"/my/{key}/"))
                        expect(page.locator(f"[data-page={key}]")).to_be_visible()
                        self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"),width)
                        if os.getenv("MULLER_BROWSER_ARTIFACTS"):
                            page.screenshot(path=os.path.join(os.environ["MULLER_BROWSER_ARTIFACTS"],f"{key}-{width}.png"))
                page.goto(self.live_server_url+"/my/")
                page.click(".club-strip [href='/my/club/#club-card']")
                page.wait_for_function("document.querySelector('#club-card img').naturalWidth > 0")
                self.assertFalse(errors, errors)
            finally:
                browser.close()
