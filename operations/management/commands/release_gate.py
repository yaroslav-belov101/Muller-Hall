"""Read-only deployment gate; no migrations or backup creation are performed."""
from django.conf import settings
from django.core.management import BaseCommand, CommandError, call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from operations.health import runtime_checks


class Command(BaseCommand):
    help = 'Fail on unsafe deployment settings, unapplied migrations, runtime or backup checks.'

    def handle(self, *args, **options):
        if settings.DEBUG or not settings.SECURE_SSL_REDIRECT or not settings.SESSION_COOKIE_SECURE or not settings.CSRF_COOKIE_SECURE:
            raise CommandError('Production requires DEBUG off, HTTPS redirect and secure cookies.')
        if connection.vendor != 'postgresql':
            raise CommandError('Production release requires PostgreSQL; SQLite remains available for development.')
        if not settings.RATELIMIT_REDIS_URL:
            raise CommandError('Production release requires shared Redis rate limiting.')
        if not settings.STAFF_MFA_REQUIRED:
            raise CommandError('Production release requires staff MFA.')
        call_command('check', deploy=True, fail_level='WARNING', stdout=self.stdout)
        executor = MigrationExecutor(connection)
        if executor.migration_plan(executor.loader.graph.leaf_nodes()):
            raise CommandError('Unapplied migrations; back up and migrate before release.')
        if not all(runtime_checks().values()):
            raise CommandError('Runtime checks failed.')
        call_command('verify_latest_backup', stdout=self.stdout)
        self.stdout.write(self.style.SUCCESS('Automated gate passed. Manual acceptance and PostgreSQL restore are still required.'))
