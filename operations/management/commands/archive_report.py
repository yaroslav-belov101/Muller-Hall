import csv
from django.core.management.base import BaseCommand
from operations.models import ArchivedRequestTotal

class Command(BaseCommand):
    help = 'CSV: monthly aggregate totals of purged requests (no guest identifiers).'

    def handle(self, *args, **options):
        writer = csv.writer(self.stdout, lineterminator='\n')
        writer.writerow(['month','service','status','is_walkin','requests','guests'])
        for row in ArchivedRequestTotal.objects.order_by('month','service','status','is_walkin').values_list('month','service','status','is_walkin','requests','guests'):
            writer.writerow(row)
