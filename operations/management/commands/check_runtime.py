import json
from django.core.management.base import BaseCommand, CommandError
from operations.health import runtime_checks, backup_status


class Command(BaseCommand):
    help = "Check runtime dependencies and backup freshness without printing secrets."

    def add_arguments(self, parser):
        parser.add_argument("--require-backup", action="store_true")

    def handle(self, *args, **options):
        checks = runtime_checks()
        backup = backup_status()
        self.stdout.write(json.dumps({"checks": checks, "backup": backup}, ensure_ascii=False))
        if not all(checks.values()) or (options["require_backup"] and not backup["fresh"]):
            raise CommandError("Runtime or backup check failed")
