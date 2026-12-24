from django.apps import AppConfig
from django.db.models.signals import post_migrate

from .roles import ROLES


def create_roles(sender, **kwargs):
    from django.contrib.auth.management import create_permissions
    from django.contrib.auth.models import Group, Permission

    create_permissions(sender, verbosity=0)
    for name, codenames in ROLES.items():
        group, _ = Group.objects.get_or_create(name=name)
        permissions = Permission.objects.filter(content_type__app_label="operations", codename__in=codenames)
        group.permissions.set(permissions)


class OperationsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "operations"
    verbose_name = "Работа с заявками"

    def ready(self):
        from . import auth, crm_signals  # noqa: F401
        post_migrate.connect(create_roles, sender=self)
        from django.core.signals import got_request_exception
        got_request_exception.connect(signal_fault, dispatch_uid="service.fault")


def signal_fault(sender, **kwargs):
    from django.core.cache import cache
    try:
        cache.set("service:server-error", True, 900)
    except Exception:
        pass
