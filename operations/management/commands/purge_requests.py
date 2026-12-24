from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from operations.db_transactions import operational_write
from django.db.models import Q, F
from collections import defaultdict
from django.utils import timezone

from operations.booking import business_date
from operations.models import ArchivedRequestTotal, ChangeLog, GuestRequest, WaitlistEntry


class Command(BaseCommand):
    help = "Архивирует и удаляет старые завершённые/отменённые заявки и устаревшие визиты без брони, сохраняя актуальные визиты."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, required=True, help="Возраст заявки в днях")
        parser.add_argument("--dry-run", action="store_true", help="Только показать, сколько записей будет удалено")

    @operational_write()
    def handle(self, *args, **options):
        if options["days"] < 1:
            raise CommandError("--days должен быть не меньше 1.")
        now = timezone.now()
        border = now - timedelta(days=options["days"])
        # A booking can be created long before the visit. Keep recent/current/future visits.
        cutoff_day = business_date(border)
        # «Гости без брони» удаляются по сроку в любом статусе: персональных данных в них нет, а «зависшие» записи не нужны.
        qs = GuestRequest.objects.filter(created_at__lt=border).filter(
            Q(status__in=[GuestRequest.Status.COMPLETED, GuestRequest.Status.CANCELLED]) | Q(is_walkin=True)
        ).filter(Q(visit_date__isnull=True) | Q(visit_date__lt=cutoff_day)).exclude(service_order__state="open")
        count = qs.count()
        waitlist = WaitlistEntry.objects.filter(created_at__lt=border).filter(
            ~Q(status=WaitlistEntry.Status.WAITING) | Q(visit_date__lt=cutoff_day)
        )
        waiting_count = waitlist.count()
        if options["dry_run"]:
            self.stdout.write(f"Будет удалено заявок: {count}")
            self.stdout.write(f"Будет удалено записей листа ожидания: {waiting_count}")
            return
        # Lock the exact set being archived; aggregate and delete in one transaction.
        rows = list(qs.select_for_update().values_list('pk', 'visit_date', 'created_at', 'service', 'status', 'is_walkin', 'guests', 'cancellation_reason'))
        buckets = defaultdict(lambda: [0, 0, 0, 0, 0])
        for pk, visit_date, created_at, service, status, walkin, guests, reason in rows:
            month = (visit_date or timezone.localtime(created_at).date()).replace(day=1)
            bucket = buckets[(month, service, status, walkin)]
            bucket[0] += 1
            bucket[1] += guests
            if status == GuestRequest.Status.CANCELLED and not walkin:
                if reason == GuestRequest.CancellationReason.NO_SHOW:
                    bucket[2] += 1
                elif reason == GuestRequest.CancellationReason.GUEST:
                    bucket[3] += 1
                elif reason == GuestRequest.CancellationReason.STAFF:
                    bucket[4] += 1
        for (month, service, status, walkin), (requests, guests, no_show, guest_cancel, staff_cancel) in sorted(buckets.items()):
            total, _ = ArchivedRequestTotal.objects.get_or_create(month=month, service=service, status=status, is_walkin=walkin)
            ArchivedRequestTotal.objects.filter(pk=total.pk).update(requests=F('requests') + requests, guests=F('guests') + guests,
                no_show_count=F('no_show_count') + no_show, guest_cancel_count=F('guest_cancel_count') + guest_cancel,
                staff_cancel_count=F('staff_cancel_count') + staff_cancel)
        qs = GuestRequest.objects.filter(pk__in=[row[0] for row in rows])
        count = len(rows)
        ChangeLog.objects.filter(request__in=qs).update(changes={}, ip_address=None, summary="История удалённой заявки")
        qs.delete()
        self.stdout.write(self.style.SUCCESS(f"Удалено заявок: {count}"))
        waitlist.delete()
        self.stdout.write(f"Удалено записей листа ожидания: {waiting_count}")
