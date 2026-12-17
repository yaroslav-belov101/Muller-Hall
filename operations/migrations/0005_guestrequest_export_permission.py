from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("operations", "0004_sync_comment_verbose_name"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="guestrequest",
            options={
                "ordering": ["-created_at"],
                "permissions": [("export_guestrequest", "Может выгружать заявки в CSV")],
                "verbose_name": "Заявка",
                "verbose_name_plural": "Заявки",
            },
        ),
    ]
