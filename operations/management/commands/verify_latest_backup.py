from pathlib import Path
import time
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection


class Command(BaseCommand):
    help = "Verify newest backup and fail if it is missing or stale."

    def add_arguments(self, parser):
        parser.add_argument("--dir")
        parser.add_argument("--max-age-hours", type=int, default=settings.BACKUP_MAX_AGE_HOURS)

    def handle(self, *args, **options):
        directory = Path(options["dir"] or settings.BACKUP_DIR)
        if options["max_age_hours"] < 1:
            raise CommandError("max age must be positive")
        suffix = "*.dump" if connection.vendor == "postgresql" else "*.sqlite3.gz"
        files = [p for p in directory.glob("muller-"+suffix) if p.is_file() and not p.is_symlink()]
        if not files:
            raise CommandError("No matching backup found")
        latest = max(files, key=lambda p:p.stat().st_mtime)
        if time.time()-latest.stat().st_mtime > options["max_age_hours"]*3600:
            raise CommandError("Newest backup is too old")
        call_command("verify_backup", str(latest), stdout=self.stdout)
