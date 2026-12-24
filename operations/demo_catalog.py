"""One-time enrichment of missing fields in the isolated local menu."""
import json
from pathlib import Path
from django.conf import settings
from django.core.files import File
from .db_transactions import operational_write
from .menu_data import normalize_photo
from .models import MenuItem, MenuPhoto


def catalog(mode, directory):
    if not settings.MULLER_LOCAL:
        raise ValueError("Команда доступна только на локальном стенде.")
    root = Path(directory)
    source = root / "menu.json"
    if mode == "--catalog-export":
        root.mkdir(exist_ok=True, parents=True)
        with source.open("x", encoding="utf-8") as file:
            rows = list(MenuItem.objects.order_by("pk").values("id","name","description","nutrition","allergens"))
            json.dump(rows,file,ensure_ascii=False,indent=2)
        return len(rows)
    if mode not in ("--catalog-check", "--catalog-apply"):
        raise ValueError("Проверьте название команды.")
    count = 0
    seen = set()
    rows = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(rows,list):
        raise ValueError("Нужен список блюд.")
    with operational_write():
        for row in rows:
            if not isinstance(row,dict) or type(row.get("id")) is not int or row["id"] in seen:
                raise ValueError("Проверьте номера блюд и повторы.")
            pk = row["id"]
            seen.add(pk)
            item = MenuItem.objects.filter(pk=pk).first()
            if not item or item.name != row.get("name"):
                raise ValueError(f"Изменилась позиция №{pk}. Выгрузите список заново.")
            fields = []
            for name in ("description","nutrition","allergens"):
                value = row.get(name, "")
                if not isinstance(value,str):
                    raise ValueError(f"Ожидался текст для №{pk} ({name}).")
                if value.strip() and not getattr(item,name):
                    field = item._meta.get_field(name)
                    setattr(item,name,field.clean(value.strip(),item))
                    fields.append(name)
            files = [root/f"{pk}.{ext}" for ext in ("jpg","jpeg","webp","png") if (root/f"{pk}.{ext}").is_file()]
            if len(files)>1:
                raise ValueError(f"Выберите одно фото для №{pk}.")
            if files and not item.photo_hash:
                if files[0].is_symlink():
                    raise ValueError("Используйте обычные файлы фотографий.")
                with files[0].open("rb") as stream:
                    payload, item.photo_hash = normalize_photo(File(stream))
                fields.append("photo_hash")
                if mode=="--catalog-apply":
                    MenuPhoto.objects.update_or_create(item=item,defaults={"data":payload})
            if fields:
                count += 1
                if mode=="--catalog-apply":
                    item.save(update_fields=fields+["updated_at"])
    return count
