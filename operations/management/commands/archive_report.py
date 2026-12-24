import csv
from django.core.management.base import BaseCommand
from operations.models import ArchivedRequestTotal


class Command(BaseCommand):
    help = 'CSV: monthly aggregate totals of purged requests (no guest identifiers).'

    def add_arguments(self, parser):
        parser.add_argument("--cancellations", action="store_true", help="Append classified cancellation counters")

    def handle(self, *args, **options):
        fields = ["month", "service", "status", "is_walkin", "requests", "guests"]
        if options["cancellations"]:
            fields += ["no_show_count", "guest_cancel_count", "staff_cancel_count"]
        writer = csv.writer(self.stdout, lineterminator="\n")
        writer.writerow(fields)
        for row in ArchivedRequestTotal.objects.order_by("month","service","status","is_walkin").values_list(*fields):
            writer.writerow(row)
