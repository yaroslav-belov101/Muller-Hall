from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [('operations', '0026_guest_service')]
    operations = [migrations.CreateModel(name='ArchivedRequestTotal', fields=[
        ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
        ('month', models.DateField()), ('service', models.CharField(max_length=20)),
        ('status', models.CharField(max_length=20)), ('is_walkin', models.BooleanField(default=False)),
        ('requests', models.PositiveBigIntegerField(default=0)), ('guests', models.PositiveBigIntegerField(default=0)),
    ], options={'constraints': [models.UniqueConstraint(fields=('month','service','status','is_walkin'), name='archive_month_bucket_unique')]})]
