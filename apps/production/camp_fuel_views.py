from decimal import Decimal
from io import BytesIO
from urllib.parse import urlencode
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied,ValidationError
from django.http import HttpResponse
from django.shortcuts import render,redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods
from core.permissions import require_roles,role_code
from core.fact_edit_window import window_context,require_fact_day
from . import transport,camp_fuel,fuel_access
from .camp_fuel_models import CampFuelDay,ENTRY_FUEL_CHOICES,FUEL_CHOICES,mass_kilograms,mass_tonnes,volume_liters


class Selector(forms.Form):
    camp=forms.ModelChoiceField(label='Местонахождение',queryset=None)
    date=forms.DateField(label='Дата',widget=forms.DateInput(format='%Y-%m-%d',attrs={'type':'date'}))
    fuel_type=forms.ChoiceField(label='Вид топлива',choices=ENTRY_FUEL_CHOICES)
    def __init__(self,*args,user,include_legacy=False,**kwargs):
        super().__init__(*args,**kwargs);self.fields['camp'].queryset=fuel_access.camps_for(user)
        if include_legacy:self.fields['fuel_type'].choices=[*ENTRY_FUEL_CHOICES,('TOTAL','Общий ГСМ · архив')]


class DayForm(forms.Form):
    opening=forms.DecimalField(label='Остаток на начало, л',min_value=0,max_digits=18,decimal_places=0)
    received=forms.DecimalField(label='Объём прихода, л',min_value=0,max_digits=18,decimal_places=0)
    received_density=forms.DecimalField(label='Плотность прихода, кг/л',min_value=Decimal('.000001'),max_digits=9,decimal_places=6,required=False,help_text='Укажите плотность именно этой поставки, например 0,840.',widget=forms.NumberInput(attrs={'step':'0.000001','placeholder':'0,840','inputmode':'decimal'}))
    consumed=forms.DecimalField(label='Объём расхода, л',min_value=0,max_digits=18,decimal_places=0)
    consumed_density=forms.DecimalField(label='Плотность расхода, кг/л',min_value=Decimal('.000001'),max_digits=9,decimal_places=6,required=False,help_text='Укажите плотность топлива, отпущенного со склада.',widget=forms.NumberInput(attrs={'step':'0.000001','placeholder':'0,840','inputmode':'decimal'}))
    opening_density=forms.DecimalField(label='Плотность на начало дня, кг/л',min_value=Decimal('.000001'),max_digits=9,decimal_places=6,required=False,help_text='Например, 0,840 кг/л. Если плотность неизвестна, оставьте поле пустым.',widget=forms.NumberInput(attrs={'step':'0.000001','placeholder':'0,840','inputmode':'decimal'}))
    closing_density=forms.DecimalField(label='Плотность на конец дня, кг/л',min_value=Decimal('.000001'),max_digits=9,decimal_places=6,required=False,help_text='Фактическая плотность остатка на конец выбранного дня.',widget=forms.NumberInput(attrs={'step':'0.000001','placeholder':'0,840','inputmode':'decimal'}))
    comment=forms.CharField(label='Комментарий',max_length=4000,required=False,widget=forms.Textarea(attrs={'rows':2}))
    signed=forms.CharField(widget=forms.HiddenInput)
    def __init__(self,*args,previous=None,**kwargs):
        super().__init__(*args,**kwargs)
        if previous:
            self.fields['opening'].disabled=True
            self.initial['opening']=volume_liters(previous.actual_balance)
            self.fields['opening'].help_text=f'Остаток за {previous.date:%d.%m.%Y}. Переносится автоматически.'
            if self.initial.get('opening_density') is not None and self.initial['opening_density']==previous.closing_density:self.fields['opening_density'].help_text=f'Предыдущее значение за {previous.date:%d.%m.%Y}; при необходимости уточните плотность на начало дня.'
        else:self.fields['opening'].help_text='Начальный запас задаётся при начале учёта. Дальше остаток переносится автоматически.'
    def clean(self):
        data=super().clean()
        for volume,density,label in [('received','received_density','прихода'),('consumed','consumed_density','расхода')]:
            if data.get(volume) and data.get(density) is None:self.add_error(density,f'Укажите плотность {label}, чтобы рассчитать килограммы.')
        for field in ['opening','received','consumed']:
            if data.get(field) is not None:data[field]=data[field]/Decimal(1000)
        return data


def excel(camp,fuel_type,rows):
    from openpyxl import Workbook
    from openpyxl.styles import Font
    book=Workbook();sheet=book.active;sheet.title=dict(FUEL_CHOICES)[fuel_type][:31]
    sheet.append(['Дата','Местонахождение','Остаток на начало, л','Плотность на начало, кг/л','Остаток на начало, кг','Приход, л','Плотность прихода, кг/л','Приход, кг','Расход, л','Плотность расхода, кг/л','Расход, кг','Движение за сутки, л','Движение за сутки, кг','Остаток на конец, л','Плотность на конец, кг/л','Остаток на конец, кг','Комментарий','Первоначальный автор'])
    for row in rows:
        sheet.append([row.date,camp.name,row.opening_liters,row.opening_density,row.opening_kilograms,row.received_volume_liters,row.received_density,row.received_kilograms,row.consumed_volume_liters,row.consumed_density,row.consumed_kilograms,row.movement_liters,row.movement_kilograms,row.closing_liters,row.closing_density,row.closing_kilograms,row.comment,str(row.recorded_by or '')])
        sheet.cell(sheet.max_row,1).number_format='DD.MM.YYYY'
        for column in [4,7,10,15]:sheet.cell(sheet.max_row,column).number_format='0.000000'
        for column in [5,8,11,13,16]:sheet.cell(sheet.max_row,column).number_format='0.000'
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value,str):cell.data_type='s'
    for cell in sheet[1]:cell.font=Font(bold=True)
    sheet.freeze_panes='C2';sheet.auto_filter.ref=sheet.dimensions
    for col in sheet.columns:sheet.column_dimensions[col[0].column_letter].width=min(55,max(18,max(len(str(c.value or '')) for c in col)+2))
    stream=BytesIO();book.save(stream)
    response=HttpResponse(stream.getvalue(),content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition']=f'attachment; filename="camp-fuel-{fuel_type.lower()}.xlsx"';return response


@login_required
@require_http_methods(['GET','POST'])
def board(request):
    require_roles(request.user,fuel_access.OPERATORS if request.method=='POST' else fuel_access.READERS)
    source=request.POST if request.method=='POST' else request.GET
    first=fuel_access.camps_for(request.user).first()
    defaults={'camp':str(first.pk) if first else '', 'date':str(timezone.localdate()),'fuel_type':'DIESEL'}
    selector=Selector({**defaults,**source.dict()},user=request.user,include_legacy=request.method=='GET' and source.get('fuel_type')=='TOTAL')
    context={'selector':selector}
    if not first:return render(request,'production/camp_fuel.html',context,status=400 if request.method=='POST' else 200)
    if not selector.is_valid():return render(request,'production/camp_fuel.html',context,status=400)
    camp,day,fuel_type=(selector.cleaned_data[k] for k in ('camp','date','fuel_type'))
    if request.method=='POST' and fuel_type not in dict(ENTRY_FUEL_CHOICES):raise PermissionDenied('Общий журнал ГСМ доступен только для просмотра. Выберите дизельное топливо или бензин АИ-95.')
    fuel_access.authorize(request.user,camp,False)
    context.update(window_context(request.user,day))
    editable=context['fact_day_editable'] and role_code(request.user) in fuel_access.OPERATORS and fuel_type in dict(ENTRY_FUEL_CHOICES)
    if request.method=='POST':
        try:require_fact_day(request.user,day)
        except ValidationError as exc:raise PermissionDenied('; '.join(exc.messages))
    previous,current,signed=camp_fuel.entry_snapshot(request.user,camp,day,fuel_type)
    opening=previous.actual_balance if previous else current.opening_balance if current else Decimal(0)
    initial={'opening':volume_liters(opening),'received':current.received_volume_liters if current else 0,'consumed':current.consumed_volume_liters if current else 0,
        'opening_density':current.opening_density if current else previous.closing_density if previous else None,
        'received_density':current.received_density if current else None,'consumed_density':current.consumed_density if current else None,'closing_density':current.closing_density if current else None,
        'comment':current.comment if current else '', 'signed':signed}
    form=DayForm(request.POST if request.method=='POST' else None,initial=initial,previous=previous)
    if request.method=='POST' and form.is_valid():
        values=dict(form.cleaned_data)
        for field in ['opening_density','received_density','consumed_density','closing_density']:
            if field not in request.POST:values.pop(field,None)
        try:camp_fuel.save_day(request.user,camp,day,fuel_type,**values)
        except ValidationError as exc:form.add_error(None,'; '.join(exc.messages))
        else:
            messages.success(request,f'Баланс «{dict(FUEL_CHOICES)[fuel_type]}» сохранён. Остатки следующих дней пересчитаны; история изменений сохранена.')
            return redirect(reverse('production:camp_fuel')+'?'+urlencode(selector.cleaned_data|{'camp':camp.pk}))
    rows=camp_fuel.ledger(camp,fuel_type).filter(date__lte=day).select_related('recorded_by')
    if request.GET.get('export')=='xlsx':return excel(camp,fuel_type,rows)
    fragment=request.GET.get('fragment')
    if fragment=='ledger':return render(request,'production/_camp_fuel_ledger.html',{'rows':rows.order_by('-date')[:60],'camp':camp,'fuel_type':fuel_type})
    if fragment=='revisions':
        from .history_views import visible_revisions,changes
        entity_ids=[str(pk) for pk in camp_fuel.ledger(camp,fuel_type).values_list('pk',flat=True)]
        revisions=visible_revisions(request.user).filter(entity_type='production.campfuelday',entity_id__in=entity_ids).order_by('-created_at')[:30]
        for revision in revisions:revision.changes=changes(revision)
        return render(request,'production/_camp_fuel_revisions.html',{'revisions':revisions})
    closing=current.actual_balance if current else opening
    fragment_query=urlencode({'camp':camp.pk,'date':str(day),'fuel_type':fuel_type})
    fuel_tabs=[{'value':value,'label':label,'active':value==fuel_type,
        'url':'?'+urlencode({'camp':camp.pk,'date':str(day),'fuel_type':value})} for value,label in ENTRY_FUEL_CHOICES]
    legacy_available=CampFuelDay.objects.filter(company=request.user.company,camp=camp,fuel_type='TOTAL').exists()
    context.update(camp=camp,day=day,fuel_type=fuel_type,fuel_label=dict(FUEL_CHOICES)[fuel_type],form=form,editable=editable,current=current,
        opening=opening,closing=closing,opening_liters=volume_liters(opening),closing_liters=volume_liters(closing),opening_density=initial['opening_density'],closing_density=initial['closing_density'],
        opening_kilograms=mass_kilograms(opening,initial['opening_density']),closing_kilograms=mass_kilograms(closing,initial['closing_density']),
        opening_tonnes=mass_tonnes(opening,initial['opening_density']),closing_tonnes=mass_tonnes(closing,initial['closing_density']),ledger_url='?'+fragment_query+'&fragment=ledger',revisions_url='?'+fragment_query+'&fragment=revisions',
        fuel_tabs=fuel_tabs,legacy=fuel_type=='TOTAL',legacy_available=legacy_available,
        legacy_url='?'+urlencode({'camp':camp.pk,'date':str(day),'fuel_type':'TOTAL'}),
        query=urlencode({'camp':camp.pk,'date':str(day),'fuel_type':fuel_type}),camp_query=urlencode({'camp':camp.pk,'date':str(day),'fuel_type':fuel_type}))
    return render(request,'production/camp_fuel.html',context,status=400 if request.method=='POST' else 200)
