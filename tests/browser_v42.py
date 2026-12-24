"""CRM mobile/desktop acceptance. Run in Chromium CI."""
import os
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from operations.booking import business_date
from operations.models import GuestRequest
from operations.roles import ADMIN
from operations.tests import PLAIN_STATIC


@override_settings(STORAGES=PLAIN_STATIC, REQUEST_NOTIFICATION_EMAIL="", GUEST_MAIL_ENABLED=False)
class CRMBrowserTests(StaticLiveServerTestCase):
    def test_mobile_search_preferences_duplicate_and_clear(self):
        from playwright.sync_api import sync_playwright, expect
        user = get_user_model().objects.create_user(username="admin-browser42", password="CRM-test-pass!", is_staff=True)
        user.groups.add(Group.objects.get(name=ADMIN))
        today = business_date()
        a = GuestRequest.objects.create(name="Семён Иванов", phone="+79001112233", status="completed", service="table", visit_date=today-timedelta(days=3))
        GuestRequest.objects.create(name="Новое имя",phone="8 (900) 111-22-33",service="bowling",status="new",visit_date=today)
        b = GuestRequest.objects.create(name="СЕМЕН ИВАНОВ",phone="+79001112244",service="table",status="cancelled",cancellation_reason="no_show")
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv("MULLER_CHROMIUM_PATH") or None, args=["--no-sandbox","--disable-dev-shm-usage"])
            try:
                page=browser.new_page(viewport={"width":390,"height":844},locale="ru-RU")
                errors=[]
                page.on("pageerror", lambda e:errors.append(str(e)))
                page.goto(self.live_server_url+reverse("login"))
                page.locator("[name=username]").fill(user.username)
                page.locator("[name=password]").fill("CRM-test-pass!")
                page.locator("button[type=submit]").click()
                page.goto(self.live_server_url+reverse("customer_list"))
                page.locator("input[name=q]").fill("семён иванов")
                page.get_by_role("button",name="Найти",exact=True).click()
                expect(page.locator(".crm-customer-row")).to_have_count(2)
                self.assertNotIn("?", page.url)
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"),391)
                page.locator(".crm-customer-row").filter(has_text="Новое имя").get_by_role("link",name="Карточка").click()
                expect(page.locator(".crm-callout")).to_contain_text("разные имена")
                expect(page.locator(".crm-candidate a")).to_have_attribute("href",reverse("customer_detail",args=[b.customer_id]))
                page.locator("select[name=preferred_seating]").select_option("window")
                page.locator("select[name=preferred_service]").select_option("bowling")
                page.locator("textarea[name=note]").fill("Тестовое предпочтение")
                page.get_by_role("button",name="Сохранить карточку").click()
                expect(page.locator("select[name=preferred_seating]")).to_have_value("window")
                page.locator(".crm-history-filter select[name=status]").select_option("completed")
                page.get_by_role("button",name="Показать",exact=True).click()
                expect(page.locator(".crm-history-row")).to_have_count(1)
                page.locator(".crm-privacy summary").click()
                page.locator("[name=confirm_clear]").check()
                page.get_by_role("button",name="Очистить",exact=True).click()
                expect(page.locator("textarea[name=note]")).to_have_value("")
                expect(page.locator(".crm-history-row")).to_have_count(2)
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"),391)
                self.assertEqual(errors,[])
            finally:
                browser.close()
        a.customer.refresh_from_db()
        self.assertEqual(a.customer.preferred_seating,"")
