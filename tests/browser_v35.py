"""Manual browser scenario for first-time 2FA enrollment and recovery login."""
import os
import time
from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from operations.mfa import hotp
from operations.models import StaffMFA
from operations.tests import PLAIN_STATIC


@override_settings(STORAGES=PLAIN_STATIC, MFA_ENCRYPTION_KEY=Fernet.generate_key().decode(),
                   STAFF_MFA_REQUIRED=True, MFA_ATTEMPT_LIMIT=100)
class StaffSecurityBrowserTests(StaticLiveServerTestCase):
    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_superuser(username="browser-v35", password="Browser-35-test-password!")

    def test_setup_and_recovery(self):
        from playwright.sync_api import sync_playwright, expect
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv("MULLER_CHROMIUM_PATH") or None,
                args=["--no-sandbox", "--disable-dev-shm-usage"])
            try:
                page = browser.new_page(viewport={"width":390, "height":844}, is_mobile=True, has_touch=True, locale="ru-RU")
                page.route("https://fonts.googleapis.com/**", lambda route: route.abort())
                errors=[]
                page.on("pageerror", lambda e:errors.append(str(e)))
                def login():
                    page.goto(self.live_server_url+reverse("login"))
                    page.locator("[name=username]").fill(self.user.username)
                    page.locator("[name=password]").fill("Browser-35-test-password!")
                    page.locator("button[type=submit]").click()
                login()
                expect(page.get_by_role("heading",name="Защита аккаунта")).to_be_visible()
                page.locator("input[name=password]").fill("Browser-35-test-password!")
                page.get_by_role("button",name="Начать настройку").click()
                seed=page.locator("#mfa-secret").input_value()
                page.locator("input[name=code]").fill(hotp(seed,int(time.time())//30))
                page.get_by_role("button",name="Включить 2FA").click()
                expect(page.locator(".security-codes li")).to_have_count(8)
                recovery=page.locator(".security-codes li").first.text_content()
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth+1"))
                page.get_by_role("link",name="Я сохранил коды").click()
                expect(page.get_by_role("heading",name="Рабочее место",exact=True)).to_be_visible()
                page.locator(".logout-mobile button").click()
                login()
                expect(page.get_by_role("heading",name="Проверка входа")).to_be_visible()
                page.goto(self.live_server_url+"/django-admin/")
                expect(page.get_by_role("heading",name="Проверка входа")).to_be_visible()
                page.locator("input[name=code]").fill(recovery)
                page.get_by_role("button",name="Подтвердить вход").click()
                expect(page.locator("#site-name")).to_be_visible()
                self.assertEqual(errors,[])
            finally:
                browser.close()
        self.assertEqual(StaffMFA.objects.get(employee=self.user).recovery_codes.filter(used_at__isnull=False).count(),1)
