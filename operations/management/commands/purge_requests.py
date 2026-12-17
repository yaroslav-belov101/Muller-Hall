from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q, F
from collections import defaultdict
from django.utils import timezone

from operations.models import ArchivedRequestTotal, ChangeLog, GuestRequest


class Command(BaseCommand):
    help = "Удаляет завершённые и отменённые заявки старше N дней (срок хранения ПДн) и обезличивает их записи в журнале."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, required=True, help="Возраст заявки в днях")
        parser.add_argument("--dry-run", action="store_true", help="Только показать, сколько записей будет удалено")

    @transaction.atomic
    def handle(self, *args, **options):
        if options["days"] < 1:
            raise CommandError("--days должен быть не меньше 1.")
        border = timezone.now() - timedelta(days=options["days"])
        # «Гости без брони» удаляются по сроку в любом статусе: персональных данных в них нет, а «зависшие» записи не нужны.
        qs = GuestRequest.objects.filter(created_at__lt=border).filter(
            Q(status__in=[GuestRequest.Status.COMPLETED, GuestRequest.Status.CANCELLED]) | Q(is_walkin=True)
        )
        count = qs.count()
        if options["dry_run"]:
            self.stdout.write(f"Будет удалено заявок: {count}")
            return
        # Lock the exact set being archived; aggregate and delete in one transaction.
        rows = list(qs.select_for_update().values_list('pk', 'visit_date', 'created_at', 'service', 'status', 'is_walkin', 'guests'))
        buckets = defaultdict(lambda: [0, 0])
        for pk, visit_date, created_at, service, status, walkin, guests in rows:
            month = (visit_date or timezone.localtime(created_at).date()).replace(day=1)
            bucket = buckets[(month, service, status, walkin)]
            bucket[0] += 1
            bucket[1] += guests
        for (month, service, status, walkin), (requests, guests) in sorted(buckets.items()):
            total, _ = ArchivedRequestTotal.objects.get_or_create(month=month, service=service, status=status, is_walkin=walkin)
            ArchivedRequestTotal.objects.filter(pk=total.pk).update(requests=F('requests') + requests, guests=F('guests') + guests)
        qs = GuestRequest.objects.filter(pk__in=[row[0] for row in rows])
        count = len(rows)
        ChangeLog.objects.filter(request__in=qs).update(changes={}, ip_address=None)
        qs.delete()
        self.stdout.write(self.style.SUCCESS(f"Удалено заявок: {count}"))
