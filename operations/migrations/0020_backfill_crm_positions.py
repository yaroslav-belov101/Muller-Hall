import hashlib
import re
import unicodedata

from django.db import migrations


def key_for(phone):
    if not phone or not re.fullmatch(r"[+\d\s()\-]+", phone):
        return ""
    digits = "".join(str(unicodedata.decimal(c)) for c in phone if c.isdecimal())
    if not phone.strip().startswith("+") and len(digits) == 10 and digits.startswith("9"):
        digits = "7" + digits
    if not phone.strip().startswith("+") and len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    return hashlib.sha256(("muller-guest-v1:" + digits).encode()).hexdigest() if 10 <= len(digits) <= 15 else ""


def backfill(apps, schema_editor):
    db = schema_editor.connection.alias
    Guest = apps.get_model("operations", "GuestRequest")
    Customer = apps.get_model("operations", "Customer")
    Notice = apps.get_model("operations", "BookingNotice")
    for item in Guest.objects.using(db).filter(is_walkin=False, customer__isnull=True).iterator():
        key = key_for(item.phone)
        if key:
            profile, _ = Customer.objects.using(db).get_or_create(key=key)
            Guest.objects.using(db).filter(pk=item.pk).update(customer_id=profile.pk)
    for item in Guest.objects.using(db).filter(status="new", consent_at__isnull=False, is_walkin=False).iterator():
        Notice.objects.using(db).get_or_create(request_id=item.pk, kind="new")


def positions(apps, schema_editor):
    db = schema_editor.connection.alias
    Group = apps.get_model("auth", "Group")
    User = apps.get_model("auth", "User")
    groups = Group.objects.using(db)
    legacy_admin = groups.filter(name="Администратор").first()
    operator = groups.filter(name="Оператор").first()
    observer = groups.filter(name="Наблюдатель").first()
    # Guards reapplication after a no-op reverse; fresh installations have no legacy groups.
    if not operator and not observer and groups.filter(name="Главный администратор").exists():
        return
    chief, _ = groups.get_or_create(name="Главный администратор")
    admin_ids = list(User.objects.using(db).filter(groups=legacy_admin).values_list("pk", flat=True)) if legacy_admin else []
    op_ids = list(User.objects.using(db).filter(groups=operator).values_list("pk", flat=True)) if operator else []
    admin, _ = groups.get_or_create(name="Администратор")
    for user in User.objects.using(db).filter(pk__in=set(admin_ids + op_ids)):
        user.groups.remove(admin)
        if operator:
            user.groups.remove(operator)
        if observer:
            user.groups.remove(observer)
        # Existing highest privilege retains access. View-only accounts require an explicit position.
        user.groups.add(chief if user.pk in admin_ids else admin)
    if operator:
        operator.delete()
    if observer:
        observer.delete()


class Migration(migrations.Migration):
    dependencies = [("operations", "0019_crm_positions_and_notices")]
    operations = [migrations.RunPython(backfill, migrations.RunPython.noop),
                  migrations.RunPython(positions, migrations.RunPython.noop)]
