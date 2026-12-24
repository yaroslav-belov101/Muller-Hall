"""Final acceptance scenario: all role-specific menus at mobile and desktop widths."""
import os

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from operations.models import ArchivedRequestTotal
from operations.roles import ADMIN, BARTENDER, CHIEF, WAITER
from operations.tests import PLAIN_STATIC


@override_settings(STORAGES=PLAIN_STATIC, STAFF_MFA_REQUIRED=False, REQUEST_NOTIFICATION_EMAIL="")
class ReleaseNavigationBrowserTests(StaticLiveServerTestCase):
    def setUp(self):
        for i, role in enumerate((CHIEF, ADMIN, BARTENDER, WAITER)):
            user = get_user_model().objects.create_user(f"role-v36-{i}", password="Browser-36-test-password!", is_staff=True)
            user.groups.add(Group.objects.get(name=role))
        ArchivedRequestTotal.objects.create(month=timezone.localdate().replace(day=1), service="table", status="completed", requests=10, guests=21)

    def test_mobile_navigation_reports_and_desktop_layout(self):
        from playwright.sync_api import sync_playwright, expect
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv("MULLER_CHROMIUM_PATH") or None,
                args=["--no-sandbox", "--disable-dev-shm-usage"])
            try:
                for i, role in enumerate((CHIEF, ADMIN, BARTENDER, WAITER)):
                    page = browser.new_page(viewport={"width":360,"height":800},locale="ru-RU",is_mobile=True,has_touch=True,accept_downloads=True)
                    errors=[]
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.route("https://fonts.googleapis.com/**", lambda route: route.abort())
                    page.goto(self.live_server_url+reverse("login"))
                    page.locator("[name=username]").fill(f"role-v36-{i}")
                    page.locator("[name=password]").fill("Browser-36-test-password!")
                    page.locator("button[type=submit]").click()
                    expect(page.get_by_role("heading",name="Рабочее место",exact=True)).to_be_visible()
                    nav=page.locator("#staff-navigation")
                    toggle=page.locator(".mobile-sections-toggle")
                    toggle.click()
                    expect(toggle).to_have_attribute("aria-expanded","true")
                    expect(nav.get_by_role("link",name="История смен")).to_be_visible()
                    expect(nav.get_by_role("link",name="Аналитика")).to_have_count(1 if role==CHIEF else 0)
                    page.keyboard.press("Escape")
                    expect(toggle).to_have_attribute("aria-expanded","false")
                    expect(toggle).to_be_focused()
                    toggle.click()
                    nav.get_by_role("link",name="История смен").click()
                    expect(nav.get_by_role("link",name="История смен")).to_have_attribute("aria-current","page")
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth+1"))
                    if role==CHIEF:
                        toggle.click()
                        nav.get_by_role("link",name="Аналитика").click()
                        page.get_by_role("link",name="Помесячный отчёт",exact=True).click()
                        expect(page.get_by_role("heading",name="Помесячная аналитика")).to_be_visible()
                        expect(page.locator(".analytics-kpi").filter(has_text="Записей в архиве").locator("strong")).to_have_text("10")
                        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth+1"))
                        with page.expect_download() as download:
                            page.get_by_role("link",name="Скачать CSV").click()
                        self.assertTrue(download.value.suggested_filename.startswith("muller-monthly-"))
                    page.set_viewport_size({"width":1366,"height":900})
                    expect(toggle).to_be_hidden()
                    expect(nav.get_by_role("link",name="Рабочее место")).to_be_visible()
                    self.assertEqual(errors,[])
                    page.close()
            finally:
                browser.close()
