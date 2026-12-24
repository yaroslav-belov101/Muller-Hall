"""Inspect delivery states and authorize a bounded manual retry."""
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from operations import mail_delivery
from operations.models import VisitReminder, WaitlistEntry


class Command(BaseCommand):
    help = "Диагностика гостевой почты без контактов; ручной повтор после проверки оператором."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=50)
        group = parser.add_mutually_exclusive_group()
        group.add_argument("--recover-stale", action="store_true", help="Отметить зависшие попытки как uncertain, без отправки")
        group.add_argument("--retry", nargs=2, metavar=("TYPE", "ID"),
                            help="waitlist UUID или reminder ID")
        parser.add_argument("--ack-possible-duplicate", action="store_true")

    def handle(self, *args, **options):
        limit = options["limit"]
        if not 1 <= limit <= 500:
            raise CommandError("--limit: 1–500")
        if options["retry"]:
            if not options["ack_possible_duplicate"]:
                raise CommandError("Остановите фоновые процессы, проверьте SMTP и явно подтвердите риск дубликата.")
            kind, raw = options["retry"]
            try:
                if kind not in ("waitlist", "reminder"):
                    raise ValueError()
                pk = UUID(raw) if kind == "waitlist" else int(raw)
                if kind == "reminder" and not 0 < pk < 2**63:
                    raise ValueError()
            except ValueError:
                raise CommandError("Укажите корректные TYPE и ID.") from None
            try:
                mail_delivery.requeue(kind, pk)
            except ValueError as exc:
                raise CommandError(str(exc)) from None
            self.stdout.write("Повтор разрешён; перед отправкой актуальность будет проверена снова.")
            return
        if options["recover_stale"]:
            self.stdout.write(f"recovered={mail_delivery.recover_stale()}")
            return
        now = timezone.now()
        self.stdout.write(" ".join(f"{key}={value}" for key, value in mail_delivery.problem_counts(now).items()))
        for kind, model, field in (("waitlist", WaitlistEntry, "mail_state"), ("reminder", VisitReminder, "state")):
            from django.db.models import Q
            rows = model.objects.filter(Q(**{field+"__in": (*mail_delivery.PROBLEM_STATES, "retry")})
                | mail_delivery.stale_filter(field, now)).order_by("pk")[:limit]
            for row in rows:
                state = getattr(row, field)
                if state == "sending":
                    state = "stale"
                self.stdout.write(f"{kind} {row.pk} {state} attempts={row.mail_attempts} visit={row.visit_date}")
