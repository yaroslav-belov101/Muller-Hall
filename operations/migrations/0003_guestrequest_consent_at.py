from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("operations", "0002_changelog_staff_note"),
    ]

    operations = [
        migrations.AddField(
            model_name="guestrequest",
            name="consent_at",
            field=models.DateTimeField(blank=True, null=True, verbose_name="Согласие на обработку ПДн"),
        ),
    ]
