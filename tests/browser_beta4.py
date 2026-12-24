"""Member password, menu and live service centre smoke tests."""
import os
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.cache import cache
from django.test import override_settings
from operations.models import GuestCall, GuestRequest, MenuGroup, MenuSection, MenuItem
from operations.tests import PLAIN_STATIC


@override_settings(STORAGES=PLAIN_STATIC, REQUEST_NOTIFICATION_EMAIL="")
class NewBrowserTests(StaticLiveServerTestCase):
    @patch("operations.member_auth.deliver")
    def test_guest_login_and_service_update(self, delivery):
        from playwright.sync_api import sync_playwright, expect
        cache.clear()
        get_user_model().objects.create_superuser("beta4-chief", password="Local-Staff-4-Test")
        section = MenuSection.objects.create(group=MenuGroup.objects.create(title="Блюда клуба"), title="Напитки клуба")
        item = MenuItem.objects.create(section=section, name="Клубный кофе", price=150, allergens="молоко")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.getenv("MULLER_CHROMIUM_PATH") or None, args=["--no-sandbox"])
            try:
                errors = []
                p = browser.new_page(viewport={"width":360,"height":800})
                p.on("pageerror",lambda e: errors.append(str(e)))
                p.set_default_timeout(7000)
                url = self.live_server_url
                p.goto(url+"/my/")
                p.fill("[name=identity]","new@example.test")
                p.check("[name=consent]")
                p.click("[value=send]")
                p.wait_for_selector("[name=code]")
                p.fill("[name=code]",delivery.call_args.args[1])
                p.click("[value=verify]")
                p.goto(url+"/my/settings/")
                p.click("#credentials summary")
                for name in ("new_password","repeat_password"):
                    p.fill(f"[name={name}]","Local-Guest-4-Test")
                p.click("[value=set_password]")
                expect(p.locator("#credentials summary")).to_contain_text("включён")
                p.click("[value=logout]")
                p.goto(url+"/my/login/")
                p.click(".welcome summary")
                p.fill("[name=login]","new@example.test")
                p.fill("[name=password]","Local-Guest-4-Test")
                p.click("[value=password]")
                p.click(".bottom [href='/my/club/']")
                expect(p.locator("#club")).to_be_visible()
                p.goto(url+"/menu/")
                p.click(".food-filter summary")
                p.fill("#avoid-food","молоко")
                dish=p.locator(f"#dish-{item.pk}")
                expect(dish).to_be_hidden()
                p.click(".reset-menu")
                dish.locator(".dish-info").click()
                expect(p.locator("#dish-sheet")).to_contain_text("Клубный кофе")
                p.click("#dish-sheet [value=add]")
                expect(p.locator("#cart-float")).to_contain_text("1")
                p.goto(url+"/staff/login/")
                p.fill("[name=username]","beta4-chief")
                p.fill("[name=password]","Local-Staff-4-Test")
                p.click("button[type=submit]")
                p.goto(url+"/staff/guests/")
                p.click("#live-open")
                expect(p.locator("#live-status")).to_contain_text("Обновлено")
                p.click("#live-panel details:first-of-type summary")
                p.check("#live-sound")
                p.click("#live-test")
                p.click("#live-close")
                from concurrent.futures import ThreadPoolExecutor
                def notify():
                    from django.db import connections
                    try:
                        v=GuestRequest.objects.create(name="Гость",phone="+79001111111",service="table",guests=2,status="confirmed")
                        GuestCall.objects.create(visit=v,kind="here")
                    finally:
                        connections.close_all()
                with ThreadPoolExecutor(max_workers=1) as pool:
                    pool.submit(notify).result()
                p.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
                expect(p.locator("#live-pop")).to_contain_text("Я на месте",timeout=17000)
                expect(p.locator(".service-grid")).to_contain_text("Я на месте")
                for path in ("/staff/workspace/","/staff/analytics/service/","/staff/hall/","/my/","/menu/"):
                    p.goto(url+path)
                    for width in (360,768,1440):
                        p.set_viewport_size(dict(width=width,height=820))
                        self.assertLessEqual(p.evaluate("document.documentElement.scrollWidth"),width+1,path)
                self.assertEqual(errors,[])
            finally:
                browser.close()
