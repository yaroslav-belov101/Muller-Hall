from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse
from operations.models import StaffShift, ShiftTable, HallTable
from operations.roles import ADMIN, WAITER, BARTENDER

from operations.tests import PLAIN_STATIC

@override_settings(STORAGES=PLAIN_STATIC)
class WorkspaceTests(TestCase):
    def test_shift_assignment_lifecycle(self):
        users = []
        for role in (ADMIN, WAITER, BARTENDER):
            user = get_user_model().objects.create_user(username=str(len(users)), is_staff=True)
            user.groups.add(Group.objects.get(name=role))
            users.append(user)
        admin, waiter, bar = users
        url = reverse('workspace')
        self.client.force_login(waiter)
        self.client.post(url, {'action':'open'})
        self.client.post(url, {'action':'open'})
        shift = StaffShift.objects.get(employee=waiter, ended_at=None)
        table = HallTable.objects.filter(kind='table', is_active=True).first()
        payload = {'action':'assign', 'shift':shift.pk, 'table':table.pk}
        self.assertEqual(self.client.post(url, payload).status_code, 403)
        self.client.force_login(bar)
        self.assertEqual(self.client.post(url, payload).status_code, 403)
        self.client.force_login(admin)
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        self.assertTrue(ShiftTable.objects.filter(shift=shift, table=table, active=True).exists())
        self.client.force_login(waiter)
        self.assertContains(self.client.get(url), table.label)
        self.client.post(url, {'action':'close'})
        shift.refresh_from_db()
        self.assertIsNotNone(shift.ended_at)
        self.assertFalse(shift.assignments.filter(active=True).exists())
