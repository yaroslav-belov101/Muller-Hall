from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion as deletion

class Migration(migrations.Migration):
    dependencies = [('operations', '0023_public_submission'), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.CreateModel(name='StaffShift', fields=[('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')), ('started_at', models.DateTimeField(auto_now_add=True)), ('ended_at', models.DateTimeField(blank=True, null=True)), ('employee', models.ForeignKey(on_delete=deletion.PROTECT, related_name='work_shifts', to=settings.AUTH_USER_MODEL))], options={'constraints':[models.UniqueConstraint(fields=['employee'], condition=models.Q(ended_at__isnull=True), name='one_open_staff_shift')]}),
        migrations.CreateModel(name='ShiftTable', fields=[('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')), ('active', models.BooleanField(default=True)), ('shift', models.ForeignKey(on_delete=deletion.CASCADE, related_name='assignments', to='operations.staffshift')), ('table', models.ForeignKey(on_delete=deletion.PROTECT, to='operations.halltable'))], options={'constraints':[models.UniqueConstraint(fields=['table'], condition=models.Q(active=True), name='one_active_table_assignment')]})]
