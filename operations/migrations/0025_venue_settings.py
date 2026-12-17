from django.db import migrations, models
import django.core.validators
import operations.models

class Migration(migrations.Migration):
    dependencies=[('operations','0024_staff_workspace')]
    operations=[
        migrations.CreateModel(name='VenueSettings',fields=[('id',models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name='ID')),('weekly',models.JSONField(default=operations.models.default_weekly_hours)),('online_enabled',models.BooleanField('Онлайн-бронирование',default=True)),('horizon',models.PositiveIntegerField('Горизонт бронирования (дней)',default=90,validators=[django.core.validators.MinValueValidator(1),django.core.validators.MaxValueValidator(365)])),('cancel_enabled',models.BooleanField('Самостоятельная отмена',default=True)),('cancel_minutes',models.PositiveIntegerField('Минимум минут до визита для отмены',default=0)),('notice_new',models.BooleanField('Уведомления о новых заявках',default=True)),('notice_cancel',models.BooleanField('Уведомления об отмене',default=True)),('email_enabled',models.BooleanField('Письма сотрудникам (при настроенном SMTP)',default=True))]),
        migrations.CreateModel(name='VenueException',fields=[('id',models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name='ID')),('day',models.DateField('Дата',unique=True)),('hours',models.CharField('Часы работы',max_length=11,blank=True)),('reason',models.CharField('Причина',max_length=160,blank=True)),('closed_tables',models.ManyToManyField(blank=True,to='operations.halltable',verbose_name='Закрытые столы и зоны'))])]
