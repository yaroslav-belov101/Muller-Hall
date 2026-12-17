from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [('operations', '0025_venue_settings')]
    operations = [migrations.AlterField(model_name='bookingnotice', name='kind', field=models.CharField(max_length=12, choices=[('new','Новая заявка'),('cancel','Гость отменил заявку'),('move','Гость перенёс визит')]))]
