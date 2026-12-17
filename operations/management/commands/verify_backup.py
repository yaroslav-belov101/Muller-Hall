import gzip
import shutil
import sqlite3
import tempfile
from pathlib import Path
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = 'Restore a SQLite gzip backup into an isolated temporary database and verify integrity.'

    def add_arguments(self, parser):
        parser.add_argument('backup')

    def handle(self, *args, **options):
        try:
            with tempfile.TemporaryDirectory() as directory:
                target = Path(directory) / 'restore.sqlite3'
                with gzip.open(options['backup'], 'rb') as src, target.open('wb') as dst:
                    shutil.copyfileobj(src, dst)
                with sqlite3.connect(target.as_uri() + '?mode=ro', uri=True) as db:
                    if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                        raise CommandError('Integrity check failed')
                    if db.execute('PRAGMA foreign_key_check').fetchone():
                        raise CommandError('Foreign key check failed')
                    db.execute('SELECT COUNT(*) FROM django_migrations').fetchone()
        except (OSError, EOFError, sqlite3.Error) as exc:
            raise CommandError('Backup restore verification failed') from exc
        self.stdout.write(self.style.SUCCESS('Isolated SQLite restore verified'))
