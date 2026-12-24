import json
from decimal import Decimal
from io import BytesIO
from pathlib import Path

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from PIL import Image

from operations.models import ChangeLog, MenuGroup, MenuItem, MenuPhoto, MenuSection
from operations.tests import PLAIN_STATIC


def make_photo():
    stream = BytesIO()
    Image.new("RGB", (1600, 900), color="#c48550").save(stream, "PNG")
    return SimpleUploadedFile("test.png", stream.getvalue(), content_type="image/png")


@override_settings(STORAGES=PLAIN_STATIC)
class MenuEditorTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        for attr, role in (("admin", "Главный администратор"), ("operator", "Администратор"), ("viewer", "Официант")):
            user = User.objects.create_user(username=attr, is_staff=True)
            user.groups.add(Group.objects.get(name=role))
            setattr(cls, attr, user)
        cls.nonstaff = User.objects.create_user(username="regular")
        cls.nonstaff.groups.add(Group.objects.get(name="Главный администратор"))

    def setUp(self):
        self.group = MenuGroup.objects.get(anchor="main")
        self.section = MenuSection.objects.get(anchor="salads")
        self.item = self.section.items.first()
        self.client.force_login(self.admin)

    def form_payload(self, item=None, **extra):
        data = {
            "section": self.section.pk, "name": "Новое блюдо", "description": "Состав блюда",
            "price": "475.50", "weight": "200 г", "position": 100, "is_visible": "on",
        }
        if item:
            data.update(version=item.updated_at.isoformat(), name=item.name,
                        description=item.description, weight=item.weight,
                        price=str(item.price) if item.price is not None else "", position=item.position)
        data.update(extra)
        return data

    def stop(self, item, state, **extra):
        return self.client.post(reverse("staff_menu_stop", args=[item.pk]), {
            "state": state, "version": item.updated_at.isoformat(), **extra})

    def test_seed_preserves_every_original_value_and_order(self):
        source = json.loads((Path(__file__).resolve().parents[1] / "operations/data/menu.json").read_text())
        self.assertEqual(MenuGroup.objects.count(), 3)
        self.assertEqual(MenuSection.objects.count(), 15)
        self.assertEqual(MenuItem.objects.count(), 94)
        for actual, expected in zip(MenuGroup.objects.all(), source["menus"], strict=True):
            self.assertEqual((actual.anchor, actual.title, actual.subtitle),
                             (expected["id"], expected["title"], expected.get("subtitle", "")))
            for section, old in zip(actual.sections.all(), expected["sections"], strict=True):
                self.assertEqual((section.anchor, section.title, section.note),
                                 (old["id"], old["title"], old.get("note", "")))
                for item, row in zip(section.items.all(), old["items"], strict=True):
                    self.assertEqual((item.name, item.description, item.weight, item.price, item.vegan),
                                     (row["name"], row.get("desc", ""), row.get("weight", ""),
                                      row.get("price"), row.get("vegan", False)))

    def test_staff_pages_and_form_version(self):
        for url in (reverse("staff_menu"), reverse("staff_menu_structure"), reverse("staff_menu_add", args=["item"]),
                    reverse("staff_menu_edit", args=["group", self.group.pk]),
                    reverse("staff_menu_edit", args=["section", self.section.pk]),
                    reverse("staff_menu_edit", args=["item", self.item.pk])):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        response = self.client.get(reverse("staff_menu_edit", args=["item", self.item.pk]))
        self.assertContains(response, self.item.updated_at.isoformat())

    def test_admin_can_add_edit_hide_and_delete(self):
        create = self.client.post(reverse("staff_menu_add", args=["item"]), self.form_payload())
        self.assertEqual(create.status_code, 302, create.content[:1000])
        dish = MenuItem.objects.get(name="Новое блюдо")
        self.assertEqual(dish.price, Decimal("475.50"))
        self.assertContains(self.client.get(reverse("menu")), "Новое блюдо")
        edit = self.client.post(reverse("staff_menu_edit", args=["item", dish.pk]),
                                self.form_payload(dish, name="Изменённое блюдо", price="500"))
        self.assertEqual(edit.status_code, 302)
        dish.refresh_from_db()
        self.assertEqual(dish.price, Decimal("500"))
        self.assertContains(self.client.get(reverse("menu")), "Изменённое блюдо")
        self.assertNotContains(self.client.get(reverse("menu")), "Новое блюдо")
        self.assertEqual(self.client.post(reverse("staff_menu_edit", args=["item", dish.pk]),
                                         self.form_payload(dish, is_visible="")).status_code, 302)
        self.assertNotContains(self.client.get(reverse("menu")), "Изменённое блюдо")
        dish.refresh_from_db()
        delete_url = reverse("staff_menu_delete", args=["item", dish.pk])
        self.assertEqual(self.client.get(delete_url).status_code, 200)
        self.assertTrue(MenuItem.objects.filter(pk=dish.pk).exists())
        self.assertEqual(self.client.post(delete_url, {"version": dish.updated_at.isoformat()}).status_code, 302)
        self.assertFalse(MenuItem.objects.filter(pk=dish.pk).exists())
        self.assertTrue(ChangeLog.objects.filter(summary__startswith="Меню:").exists())

    def test_create_group_section_move_and_hide_parent(self):
        r = self.client.post(reverse("staff_menu_add", args=["group"]), {
            "title": "Сезонное меню", "subtitle": "Новые предложения", "position": 1, "is_visible": "on"})
        self.assertEqual(r.status_code, 302)
        group = MenuGroup.objects.get(title="Сезонное меню")
        r = self.client.post(reverse("staff_menu_add", args=["section"]), {
            "group": group.pk, "title": "Сезонная категория", "position": 10, "is_visible": "on"})
        self.assertEqual(r.status_code, 302)
        section = MenuSection.objects.get(title="Сезонная категория")
        r = self.client.post(reverse("staff_menu_edit", args=["item", self.item.pk]),
                             self.form_payload(self.item, section=section.pk))
        self.assertEqual(r.status_code, 302)
        self.assertContains(self.client.get(reverse("menu")), "Сезонное меню")
        r = self.client.post(reverse("staff_menu_edit", args=["group", group.pk]), {
            "title": group.title, "subtitle": group.subtitle, "position": group.position,
            "version": group.updated_at.isoformat()})
        self.assertEqual(r.status_code, 302)
        self.assertNotContains(self.client.get(reverse("menu")), self.item.name)
        self.assertContains(self.client.get(reverse("staff_menu") + "?status=hidden"), self.item.name)

    def test_nonempty_category_cannot_be_deleted(self):
        url = reverse("staff_menu_delete", args=["section", self.section.pk])
        self.assertContains(self.client.get(url), "содержит другие позиции")
        response = self.client.post(url, {"version": self.section.updated_at.isoformat()})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(MenuSection.objects.filter(pk=self.section.pk).exists())
        self.assertTrue(MenuItem.objects.filter(pk=self.item.pk).exists())

    def test_operator_stoplist_and_public_cache(self):
        self.client.force_login(self.operator)
        self.assertEqual(self.stop(self.item, "stop").status_code, 302)
        self.item.refresh_from_db()
        self.assertTrue(self.item.is_stopped)
        site = self.client.get(reverse("menu"))
        self.assertContains(site, "Временно нет в наличии")
        self.assertIn("no-store", site.headers["Cache-Control"])
        self.assertContains(self.client.get(reverse("staff_menu") + "?status=stopped"), self.item.name)
        self.assertEqual(self.stop(self.item, "resume").status_code, 302)
        self.item.refresh_from_db()
        self.assertFalse(self.item.is_stopped)
        self.assertNotContains(self.client.get(reverse("menu")), "Временно нет в наличии")

    def test_roles_and_direct_url_permissions(self):
        create = reverse("staff_menu_add", args=["item"])
        edit = reverse("staff_menu_edit", args=["item", self.item.pk])
        delete = reverse("staff_menu_delete", args=["item", self.item.pk])
        for user in (self.operator, self.viewer):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse("staff_menu")).status_code, 200)
            for url in (create, edit, delete):
                self.assertEqual(self.client.get(url).status_code, 403)
                self.assertEqual(self.client.post(url, self.form_payload()).status_code, 403)
        self.assertEqual(self.stop(self.item, "stop").status_code, 403)
        self.client.force_login(self.nonstaff)
        self.assertEqual(self.client.get(reverse("staff_menu")).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("staff_menu")).status_code, 302)
        self.assertEqual(self.client.get(reverse("menu")).status_code, 200)

    def test_stoplist_csrf_get_and_redirect_protection(self):
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.operator)
        url = reverse("staff_menu_stop", args=[self.item.pk])
        self.assertEqual(protected.get(url).status_code, 405)
        self.assertEqual(protected.post(url, {"state": "stop"}).status_code, 403)
        response = self.stop(self.item, "stop", return_to="//example.com/")
        self.assertEqual(response.url, reverse("staff_menu"))

    def test_stale_edit_and_stop_dont_overwrite(self):
        payload = self.form_payload(self.item, name="Устаревшая правка")
        self.item.name = "Актуальное название"
        self.item.save()
        response = self.client.post(reverse("staff_menu_edit", args=["item", self.item.pk]), payload)
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "Ваши изменения не сохранены", status_code=409)
        self.item.refresh_from_db()
        self.assertEqual(self.item.name, "Актуальное название")
        self.assertEqual(self.stop(self.item, "stop", version=payload["version"]).status_code, 302)
        self.item.refresh_from_db()
        self.assertFalse(self.item.is_stopped)

    def test_photo_reencoded_and_hidden_parent_blocks_download(self):
        response = self.client.post(reverse("staff_menu_add", args=["item"]),
                                    self.form_payload(photo_upload=make_photo()))
        self.assertEqual(response.status_code, 302, response.content[:1200])
        item = MenuItem.objects.get(name="Новое блюдо")
        self.assertEqual(len(item.photo_hash), 64)
        photo = MenuPhoto.objects.get(item=item)
        self.assertLess(len(photo.data), 500 * 1024)
        with Image.open(BytesIO(photo.data)) as img:
            self.assertEqual(img.format, "JPEG")
            self.assertEqual(max(img.size), 1200)
            self.assertFalse(img.getexif())
        url = reverse("menu_photo", args=[item.pk, item.photo_hash])
        self.assertContains(self.client.get(reverse("menu")), url)
        download = self.client.get(url)
        self.assertEqual(download.headers["Content-Type"], "image/jpeg")
        self.assertIn("no-store", download.headers["Cache-Control"])
        self.assertEqual(download.content, photo.data)
        self.section.is_visible = False
        self.section.save()
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.get(reverse("staff_menu_photo", args=[item.pk])).status_code, 200)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("staff_menu_photo", args=[item.pk])).status_code, 302)

    def test_invalid_upload_and_price_are_rejected(self):
        for price in ("-10", "0", "99999999"):
            response = self.client.post(reverse("staff_menu_add", args=["item"]), self.form_payload(price=price))
            self.assertEqual(response.status_code, 400)
        fake = SimpleUploadedFile("fake.png", b"<svg><script>alert(1)</script></svg>", content_type="image/png")
        response = self.client.post(reverse("staff_menu_add", args=["item"]), self.form_payload(photo_upload=fake))
        self.assertEqual(response.status_code, 400)
        self.assertFalse(MenuItem.objects.filter(name="Новое блюдо").exists())
        self.assertFalse(MenuPhoto.objects.exists())

    def test_remove_photo_and_blank_price(self):
        self.client.post(reverse("staff_menu_add", args=["item"]), self.form_payload(photo_upload=make_photo(), price=""))
        item = MenuItem.objects.get(name="Новое блюдо")
        self.assertIsNone(item.price)
        old_url = reverse("menu_photo", args=[item.pk, item.photo_hash])
        response = self.client.post(reverse("staff_menu_edit", args=["item", item.pk]),
                                    self.form_payload(item, remove_photo="on"))
        self.assertEqual(response.status_code, 302)
        item.refresh_from_db()
        self.assertFalse(item.photo_hash)
        self.assertFalse(MenuPhoto.objects.filter(item=item).exists())
        self.assertEqual(self.client.get(old_url).status_code, 404)

    def test_cyrillic_search_and_empty_menu(self):
        response = self.client.get(reverse("staff_menu"), {"q": self.item.name.upper()})
        self.assertContains(response, self.item.name)
        self.assertContains(response, "Найдено: <b>1</b>", html=True)
        MenuGroup.objects.update(is_visible=False)
        self.assertContains(self.client.get(reverse("menu")), "Меню временно обновляется")
