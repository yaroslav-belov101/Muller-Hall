from datetime import datetime, time, timedelta
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from .db_transactions import operational_write
from django.shortcuts import render, redirect
from django.views.decorators.http import require_http_methods
from .models import VenueSettings, VenueException, HallTable, ChangeLog
from .roles import staff_role, CHIEF

DAYS = ['Понедельник','Вторник','Среда','Четверг','Пятница','Суббота','Воскресенье']

def policy():
    return VenueSettings.objects.filter(pk=1).first() or VenueSettings(pk=1)

def hours(day):
    exception = VenueException.objects.filter(day=day).first()
    return exception.hours if exception else policy().weekly[day.weekday()]

def interval(day):
    return interval_from_hours(day, hours(day))

def interval_from_hours(day, value):
    if not value:
        return None
    a,b = map(time.fromisoformat,value.split('-'))
    return datetime.combine(day,a), datetime.combine(day + timedelta(days=b<a),b)

def validate_hours(value):
    if not value:
        return ''
    try:
        import re
        if not re.fullmatch(r'\d{2}:\d{2}-\d{2}:\d{2}',value):
            raise ValueError
        a,b = map(time.fromisoformat,value.split('-'))
        if a.hour < 4 or a == b or (b<a and b.hour>=4):
            raise ValueError
    except ValueError:
        raise forms.ValidationError('Формат ЧЧ:ММ-ЧЧ:ММ; открытие с 04:00, ночное закрытие до 04:00.')
    return value

class PolicyForm(forms.ModelForm):
    class Meta:
        model=VenueSettings
        fields=['online_enabled','horizon','cancel_enabled','cancel_minutes','notice_new','notice_cancel','email_enabled']
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        for i,day in enumerate(DAYS):
            self.fields[f'day_{i}']=forms.CharField(label=day,required=False,initial=self.instance.weekly[i],help_text='Пусто — выходной',validators=[validate_hours])
    def save(self,commit=True):
        self.instance.weekly=[self.cleaned_data[f'day_{i}'] for i in range(7)]
        return super().save(commit)

class ExceptionForm(forms.ModelForm):
    hours=forms.CharField(label='Часы работы (пусто — закрыто)',required=False,validators=[validate_hours])
    class Meta:
        model=VenueException
        fields=['day','hours','reason','closed_tables']
        widgets={'day':forms.DateInput(attrs={'type':'date'}),'closed_tables':forms.CheckboxSelectMultiple}
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.fields['closed_tables'].queryset=HallTable.objects.filter(is_active=True,kind__in=['table','zone'])

@login_required
@require_http_methods(['GET','POST'])
def venue_settings(request):
    if staff_role(request.user)!=CHIEF:
        raise PermissionDenied
    obj=policy()
    form=PolicyForm(instance=obj)
    exception=ExceptionForm()
    if request.method=='POST':
        action=request.POST.get('action')
        with operational_write():
            if action=='policy':
                form=PolicyForm(request.POST,instance=obj)
                valid=form.is_valid()
                if valid: form.save()
            elif action=='exception':
                exception=ExceptionForm(request.POST)
                valid=exception.is_valid()
                if valid: exception.save()
            elif action=='delete':
                raw_id=request.POST.get('id','')
                valid=raw_id.isdecimal() and bool(VenueException.objects.filter(pk=int(raw_id)).delete()[0])
            else:
                raise PermissionDenied
            if valid:
                ChangeLog.objects.create(actor=request.user,action='updated',summary='Изменены настройки заведения: '+action)
                messages.success(request,'Настройки сохранены.')
                return redirect('venue_settings')
    return render(request,'operations/venue.html',{'form':form,'exception':exception,'exceptions':VenueException.objects.prefetch_related('closed_tables').order_by('day')})
