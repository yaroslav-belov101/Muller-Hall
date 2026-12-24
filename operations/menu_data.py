"""Чтение опубликованного меню и безопасная обработка фотографий."""
from hashlib import sha256
from io import BytesIO

from django.core.exceptions import ValidationError
from django.db.models import Prefetch
from django.urls import reverse
from PIL import Image, ImageOps, UnidentifiedImageError

from .models import MenuGroup, MenuItem, MenuSection

MAX_UPLOAD = 8 * 1024 * 1024
MAX_PIXELS = 20_000_000
MAX_PHOTO = 500 * 1024


def normalize_photo(upload):
    """Только JPEG/PNG/WebP; декодируем и заново кодируем без EXIF/чужих вложений."""
    if upload.size > MAX_UPLOAD:
        raise ValidationError("Фото должно быть не больше 8 МБ.")
    try:
        # Не доверяем расширению и MIME от браузера.
        with Image.open(upload) as source:
            if source.format not in ("JPEG", "PNG", "WEBP"):
                raise ValidationError("Поддерживаются только JPEG, PNG и WebP.")
            if source.width * source.height > MAX_PIXELS or source.width < 1 or source.height < 1:
                raise ValidationError("Разрешение фото должно быть не больше 20 мегапикселей.")
            if getattr(source, "is_animated", False):
                raise ValidationError("Загрузите неподвижную фотографию.")
            source.load()
            oriented = ImageOps.exif_transpose(source)
            oriented.thumbnail((1200, 1200), Image.Resampling.LANCZOS)
            if "A" in oriented.getbands() or "transparency" in oriented.info:
                rgba = oriented.convert("RGBA")
                image = Image.new("RGB", rgba.size, "#f5f0e9")
                image.paste(rgba, mask=rgba.getchannel("A"))
            else:
                image = oriented.convert("RGB")
            for quality in (87, 75, 62, 48):
                buffer = BytesIO()
                image.save(buffer, format="JPEG", quality=quality, optimize=True)
                payload = buffer.getvalue()
                if len(payload) <= MAX_PHOTO:
                    return payload, sha256(payload).hexdigest()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError, SyntaxError):
        raise ValidationError("Не удалось прочитать фотографию. Выберите исправный JPEG, PNG или WebP.") from None
    raise ValidationError("Не удалось сжать фотографию. Попробуйте изображение меньшего размера.")


def load_menu():
    """Публичный снимок: прежние якоря, порядок, состав и цены; скрытые позиции исключены."""
    groups = MenuGroup.objects.filter(is_visible=True).prefetch_related(Prefetch(
        "sections", queryset=MenuSection.objects.filter(is_visible=True).prefetch_related(Prefetch(
            "items", queryset=MenuItem.objects.filter(is_visible=True)))))
    menus = []
    for group in groups:
        sections = []
        for section in group.sections.all():
            items = [{
                "nutrition": item.nutrition, "allergens": item.allergens, "pk": item.pk, "name": item.name, "desc": item.description, "weight": item.weight,
                "price": item.price, "vegan": item.vegan, "stopped": item.effective_stopped,
                "photo": reverse("menu_photo", args=[item.pk, item.photo_hash]) if item.photo_hash else "",
            } for item in section.items.all()]
            if items:
                sections.append({"id": section.anchor, "title": section.title, "note": section.note, "items": items})
        if sections:
            menus.append({"id": group.anchor, "title": group.title, "subtitle": group.subtitle, "sections": sections})
    return {"menus": menus}
