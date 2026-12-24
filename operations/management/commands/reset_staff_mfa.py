from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from operations.db_transactions import operational_write
from operations.models import StaffMFA, ChangeLog


class Command(BaseCommand):
    help = "Offline recovery: reset 2FA and make the user's password unusable, invalidating sessions."

    def add_arguments(self, parser):
        parser.add_argument("username")
        parser.add_argument("--confirm", action="store_true", help="Confirm password and 2FA reset after identity verification.")

    def handle(self, *args, **options):
        if not options["confirm"]:
            raise CommandError("Verify the employee's identity first. Use --confirm to reset 2FA and disable the old password.")
        with operational_write():
            user = get_user_model().objects.select_for_update().filter(username=options["username"], is_staff=True).first()
            if not user:
                raise CommandError("Staff account not found.")
            user.set_unusable_password()
            user.save(update_fields=["password"])
            StaffMFA.objects.filter(employee=user).delete()
            ChangeLog.objects.create(actor=user, action=ChangeLog.Action.UPDATED,
                                     summary="Восстановление 2FA оператором; прежний пароль отключён")
        self.stdout.write(self.style.SUCCESS("2FA reset and old password disabled. Set a new password with changepassword and reenroll."))
