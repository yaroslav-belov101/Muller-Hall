"""One write gate for venue invariants. A small single-venue system favors correctness over write parallelism."""
from contextlib import contextmanager
from django.db import connections, transaction

# Stable private namespace/key, shared by every cooperating process of this application.
LOCK_NAMESPACE = 1297435724
LOCK_RESOURCE = 35


@contextmanager
def operational_write(using="default"):
    """Acquire a PG transaction lock before reading availability, versions, or assignments.

    SQLite keeps its existing IMMEDIATE transaction. PostgreSQL uses default READ COMMITTED:
    a transaction waiting for this lock must perform its business reads after acquiring it.
    This does not protect direct SQL writes or alternate applications that ignore the gate.
    """
    with transaction.atomic(using=using):
        connection = connections[using]
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [LOCK_NAMESPACE, LOCK_RESOURCE])
        yield
