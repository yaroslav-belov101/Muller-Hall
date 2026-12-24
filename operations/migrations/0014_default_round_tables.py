"""Give selected default tables a round top; manually repositioned tables are left untouched."""
from django.db import migrations


DEFAULT_ROUNDS = {
    "50": (290, 130, 65, 65),
    "52": (610, 130, 65, 65),
    "55": (530, 195, 65, 65),
    "58": (690, 435, 60, 50),
    "65": (600, 435, 60, 50),
}


def apply(apps, schema_editor):
    HallTable = apps.get_model("operations", "HallTable")
    for label, (x, y, w, h) in DEFAULT_ROUNDS.items():
        HallTable.objects.filter(label=label, x=x, y=y, w=w, h=h).update(shape="circle")


class Migration(migrations.Migration):
    dependencies = [("operations", "0013_halltable_circle_shape")]
    operations = [migrations.RunPython(apply, migrations.RunPython.noop)]
