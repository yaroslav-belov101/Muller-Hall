from django.core.management.base import BaseCommand, CommandError
from operations.guest_jobs import process_guest_jobs


class Command(BaseCommand):
    help = "Проверяет лист ожидания и отправляет включённые гостевые письма; запускать каждые 5 минут."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100, help="Максимум записей листа и напоминаний за запуск (1–500)")

    def handle(self, *args, **options):
        limit = options["limit"]
        if not 1 <= limit <= 500:
            raise CommandError("--limit: 1–500")
        counts = process_guest_jobs(limit)
        self.stdout.write(" ".join(f"{key}={value}" for key, value in counts.items()))
        if counts["mail_failed"]:
            self.stderr.write("Некоторые письма не отправлены. Проверьте конфигурацию SMTP и свяжитесь с гостями вручную.")
        if counts["mail_uncertain"]:
            self.stderr.write("Обнаружены прерванные попытки. Проверьте mail_jobs; автоматического повтора не будет.")
