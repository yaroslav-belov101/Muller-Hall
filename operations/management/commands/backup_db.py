import gzip
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

PREFIX = "muller-"


class Command(BaseCommand):
    help = (
        "Резервная копия SQLite на работающем сервере: снимок через sqlite3 backup API, проверка целостности, "
        "сжатие gzip и удаление старых копий."
    )

    def add_arguments(self, parser):
        parser.add_argument("--dir", help="Каталог для копий (по умолчанию BACKUP_DIR из настроек)")
        parser.add_argument("--keep", type=int, default=14, help="Сколько последних копий хранить (по умолчанию 14)")
        parser.add_argument("--source", help="Путь к файлу базы (по умолчанию база из настроек)")

    def handle(self, *args, **options):
        source = options["source"]
        if not source:
            db = settings.DATABASES["default"]
            if db["ENGINE"] != "django.db.backends.sqlite3":
                raise CommandError("Команда работает только с SQLite. Для другой СУБД используйте её штатные средства.")
            source = db["NAME"]
        source = Path(source)
        if not source.is_file():
            raise CommandError(f"Файл базы не найден: {source}")
        if options["keep"] < 1:
            raise CommandError("--keep должен быть не меньше 1.")

        target_dir = Path(options["dir"] or settings.BACKUP_DIR)
        target_dir.mkdir(parents=True, exist_ok=True)
        # Фиксированная ширина с микросекундами: имена сортируются по времени, и две копии подряд не совпадают.
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        final = target_dir / f"{PREFIX}{stamp}.sqlite3.gz"
        snapshot = final.with_suffix("")  # .sqlite3 без .gz
        partial = final.with_name(final.name + ".part")

        try:
            self._snapshot(source, snapshot)
            with snapshot.open("rb") as src, gzip.open(partial, "wb", compresslevel=6) as dst:
                shutil.copyfileobj(src, dst)
            partial.replace(final)
        finally:
            snapshot.unlink(missing_ok=True)
            partial.unlink(missing_ok=True)

        removed = self._rotate(target_dir, options["keep"])
        size_kb = final.stat().st_size / 1024
        self.stdout.write(self.style.SUCCESS(f"Копия создана: {final} ({size_kb:.0f} КБ). Удалено старых: {removed}."))

    @staticmethod
    def _snapshot(source, destination):
        src = sqlite3.connect(f"file:{source}?mode=ro", uri=True, timeout=30)
        dst = sqlite3.connect(destination)
        try:
            src.backup(dst)
            result = dst.execute("PRAGMA integrity_check").fetchone()[0]
            if result != "ok":
                raise CommandError(f"Копия не прошла проверку целостности: {result}")
        finally:
            dst.close()
            src.close()

    @staticmethod
    def _rotate(directory, keep):
        copies = sorted(directory.glob(f"{PREFIX}*.sqlite3.gz"))  # имя содержит время, порядок по имени = по времени
        old = copies[:-keep] if len(copies) > keep else []
        for path in old:
            path.unlink()
        return len(old)
