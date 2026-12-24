"""Private atomic snapshots. PostgreSQL uses native tools; SQLite uses its online backup API."""
import contextlib
import gzip
import os
import shutil
import sqlite3
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

try:
    import fcntl
except ImportError:
    fcntl = None

PREFIX = "muller-"


@contextlib.contextmanager
def backup_lock(directory):
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(directory / ".backup.lock", flags, 0o600)
    try:
        if fcntl:
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        if fcntl:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def run_pg_tool(args, env=None):
    try:
        subprocess.run(args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=True, timeout=600)
    except (OSError, subprocess.SubprocessError) as exc:
        # CLI output may contain host, database name or data. Do not copy it into logs.
        raise CommandError("PostgreSQL backup tool failed. Check native tools, credentials and database availability.") from exc


def postgres_env(db):
    # Credentials are passed through process environment, never command-line arguments.
    env = os.environ.copy()
    env.update(PGHOST=str(db.get("HOST") or "localhost"), PGPORT=str(db.get("PORT") or "5432"),
               PGUSER=str(db.get("USER") or ""), PGPASSWORD=str(db.get("PASSWORD") or ""),
               PGDATABASE=str(db["NAME"]), PGSSLMODE=str(db.get("OPTIONS", {}).get("sslmode", "prefer")))
    return env


class Command(BaseCommand):
    help = "Private SQLite or PostgreSQL snapshot; verify integrity/TOC before publishing and rotate old copies."

    def add_arguments(self, parser):
        parser.add_argument("--dir", help="Каталог копий")
        parser.add_argument("--keep", type=int, default=14)
        parser.add_argument("--source", help="Optional SQLite file (never used for PostgreSQL)")

    def handle(self, *args, **options):
        db = settings.DATABASES["default"]
        source = options["source"]
        use_pg = not source and db["ENGINE"] == "django.db.backends.postgresql"
        if not use_pg:
            if not source and db["ENGINE"] != "django.db.backends.sqlite3":
                raise CommandError("Unsupported database engine")
            source = Path(source or db["NAME"])
            if not source.is_file():
                raise CommandError("SQLite source file not found.")
        if options["keep"] < 1:
            raise CommandError("--keep должен быть не меньше 1.")
        target = Path(options["dir"] or settings.BACKUP_DIR)
        target.mkdir(parents=True, mode=0o700, exist_ok=True)
        suffix = ".dump" if use_pg else ".sqlite3.gz"
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        final = target / f"{PREFIX}{stamp}{suffix}"
        try:
            with backup_lock(target), tempfile.TemporaryDirectory(prefix=".muller-backup-", dir=target) as folder:
                folder = Path(folder)
                output = folder / ("snapshot.dump" if use_pg else "snapshot.sqlite3.gz")
                if use_pg:
                    run_pg_tool(["pg_dump", "--no-password", "--format=custom", "--file", str(output)], postgres_env(db))
                    run_pg_tool(["pg_restore", "--list", str(output)])
                else:
                    snapshot = folder / "snapshot.sqlite3"
                    self._snapshot(source, snapshot)
                    with snapshot.open("rb") as src, gzip.open(output, "wb", compresslevel=6) as dst:
                        shutil.copyfileobj(src, dst)
                os.chmod(output, 0o600)
                # Same filesystem atomic publication. Failed checks never replace a good backup.
                output.replace(final)
                removed = self._rotate(target, options["keep"], suffix)
        except (OSError, sqlite3.Error) as exc:
            raise CommandError("Backup creation failed; check file permissions and free space.") from exc
        size_kb = final.stat().st_size/1024
        self.stdout.write(self.style.SUCCESS(f"Копия создана: {final} ({size_kb:.0f} КБ). Удалено старых: {removed}."))
        if use_pg:
            self.stdout.write("PostgreSQL archive table of contents verified; test restore separately.")

    @staticmethod
    def _snapshot(source, destination):
        src = sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
        dst = sqlite3.connect(destination)
        try:
            src.backup(dst)
            if dst.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or dst.execute("PRAGMA foreign_key_check").fetchone():
                raise CommandError("SQLite snapshot integrity or foreign key check failed")
        finally:
            dst.close()
            src.close()

    @staticmethod
    def _rotate(directory, keep, suffix=".sqlite3.gz"):
        copies = sorted(p for p in directory.glob(f"{PREFIX}*{suffix}") if p.is_file() and not p.is_symlink())
        old = copies[:-keep] if len(copies)>keep else []
        for path in old:
            path.unlink()
        return len(old)
