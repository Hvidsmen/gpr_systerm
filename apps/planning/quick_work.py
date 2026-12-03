"""Create a minimal catalogue work without leaving GPR/SMG planning."""
from decimal import Decimal

from django import forms
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_POST

from core.permissions import PLAN_ROLES, require_planning_object, require_roles
from apps.projects.models import ConstructionObject, Section
from apps.works.models import ComplexObject, MeasurementUnit, ProjectWork
from .models import LoadProfile


class QuickWorkForm(forms.Form):
    kind=forms.ChoiceField(choices=[
        ('simple','Обычная работа'),('object','Комплексный объект'),('composite','Комплексная работа'),
    ])
    name=forms.CharField(max_length=255,strip=True)
    section=forms.ModelChoiceField(queryset=Section.objects.none())
    complex_object=forms.ModelChoiceField(queryset=ComplexObject.objects.none(),required=False)
    unit=forms.ModelChoiceField(queryset=MeasurementUnit.objects.none(),required=False)
    load_profile=forms.ModelChoiceField(queryset=LoadProfile.objects.none(),required=False)

    def __init__(self,*args,user,construction_object,**kwargs):
        super().__init__(*args,**kwargs)
        self.user=user;self.construction_object=construction_object
        self.fields['section'].queryset=Section.objects.filter(company=user.company,construction_object=construction_object)
        self.fields['complex_object'].queryset=ComplexObject.objects.filter(company=user.company,construction_object=construction_object,is_archived=False)
        self.fields['unit'].queryset=MeasurementUnit.objects.filter(company=user.company)
        self.fields['load_profile'].queryset=LoadProfile.objects.filter(company=user.company)

    def clean(self):
        data=super().clean();kind=data.get('kind');section=data.get('section');complex_object=data.get('complex_object')
        if complex_object:
            if kind!='composite':self.add_error('complex_object','К комплексному объекту относится только комплексная работа.')
            elif section and section.pk!=complex_object.section_id:self.add_error('section','Выберите раздел комплексного объекта.')
            else:data['section']=complex_object.section
        if kind in {'simple','composite'} and not data.get('unit'):
            self.add_error('unit','Выберите единицу измерения.')
        if kind=='simple' and not data.get('load_profile'):
            self.add_error('load_profile','Для обычной работы выберите профиль нагрузки.')
        return data


def error_payload(form):
    return {'errors':{name:[str(message) for message in messages] for name,messages in form.errors.items()}}


@login_required
@require_POST
@transaction.atomic
def create(request):
    require_roles(request.user,PLAN_ROLES)
    construction_object=get_object_or_404(ConstructionObject,pk=request.POST.get('construction_object'),company=request.user.company)
    require_planning_object(request.user,construction_object.pk)
    form=QuickWorkForm(request.POST,user=request.user,construction_object=construction_object)
    if not form.is_valid():return JsonResponse(error_payload(form),status=400)
    data=form.cleaned_data;kind=data['kind']
    if kind=='object':
        complex_object=ComplexObject.objects.filter(company=request.user.company,construction_object=construction_object,
            name__iexact=data['name'],is_archived=False).first()
        created=complex_object is None
        if created:
            complex_object=ComplexObject(company=request.user.company,construction_object=construction_object,
                section=data['section'],name=data['name'])
            complex_object._section_actor=request.user
            complex_object.save()
        return JsonResponse({'created':created,'kind':'object','object':{
            'id':complex_object.pk,'name':complex_object.name,'section_id':complex_object.section_id,
        }})
    model_kind=ProjectWork.Kind.SIMPLE if kind=='simple' else ProjectWork.Kind.COMPOSITE
    duplicate=ProjectWork.objects.filter(company=request.user.company,section=data['section'],complex_object=data['complex_object'],kind=model_kind,is_archived=False,
        name__iexact=data['name'],merged_source__isnull=True,is_legacy_structure=False).first()
    created=duplicate is None
    if created:
        work=ProjectWork(company=request.user.company,section=data['section'],complex_object=data['complex_object'],kind=model_kind,
            name=data['name'],unit=data['unit'].symbol,unit_price=Decimal(0),status='PLANNED',allow_fractional=True,
            load_profile=data['load_profile'] if kind=='simple' else None)
        work._price_actor=request.user
        work.full_clean();work.save()
    else:work=duplicate
    parent=str(work.complex_object) if work.complex_object_id else 'Самостоятельные работы'
    return JsonResponse({'created':created,'kind':kind,'token':f'package:{work.pk}','option':{
        'value':f'package:{work.pk}','label':f'{parent} → {work.name}',
        'level':'package' if work.kind==ProjectWork.Kind.COMPOSITE else 'work',
        'object_id':str(work.complex_object_id or ''),'package_id':str(work.pk) if work.kind==ProjectWork.Kind.COMPOSITE else '',
    }})
