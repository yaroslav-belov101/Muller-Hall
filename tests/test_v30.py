from datetime import timedelta
from io import StringIO
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from operations.models import ArchivedRequestTotal, GuestRequest

class ArchiveTests(TestCase):
    def test_purge_aggregates_once_and_dry_run_does_not_write(self):
        row = GuestRequest.objects.create(service='table', name='Test', phone='', guests=3, status='completed')
        GuestRequest.objects.filter(pk=row.pk).update(created_at=timezone.now()-timedelta(days=40))
        call_command('purge_requests', days=30, dry_run=True, stdout=StringIO())
        self.assertFalse(ArchivedRequestTotal.objects.exists())
        call_command('purge_requests', days=30, stdout=StringIO())
        call_command('purge_requests', days=30, stdout=StringIO())
        total = ArchivedRequestTotal.objects.get()
        self.assertEqual((total.requests, total.guests), (1, 3))
        self.assertFalse(GuestRequest.objects.filter(pk=row.pk).exists())
