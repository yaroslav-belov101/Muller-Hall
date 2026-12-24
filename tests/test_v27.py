from datetime import date, datetime
from django.test import TestCase, override_settings
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.contrib.auth import get_user_model
from operations.models import VenueSettings, VenueException
from operations.booking import working_interval
from operations.venue import validate_hours

from operations.tests import PLAIN_STATIC

@override_settings(STORAGES=PLAIN_STATIC)
class VenueTests(TestCase):
    def test_default_and_exception(self):
        day=date(2030,1,7)
        self.assertIsNone(working_interval(day))
        VenueException.objects.create(day=day,hours='18:00-02:00')
        self.assertEqual(working_interval(day),(datetime(2030,1,7,18),datetime(2030,1,8,2)))
    def test_weekly(self):
        VenueSettings.objects.create(pk=1,weekly=['10:00-20:00']*7)
        self.assertEqual(working_interval(date(2030,1,7))[0].hour,10)
    def test_invalid_hours(self):
        for value in ['25:00-23:00','12:00-12:00','02:00-20:00','20:00-10:00']:
            with self.assertRaises(ValidationError): validate_hours(value)
    def test_access(self):
        user=get_user_model().objects.create_user(username='ordinary',password='test',is_staff=True)
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse('venue_settings')).status_code,403)
