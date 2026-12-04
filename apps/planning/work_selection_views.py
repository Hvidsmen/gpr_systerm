from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from django.core.exceptions import ValidationError,PermissionDenied
from django.db import transaction
from django.http import Http404,JsonResponse
from django.shortcuts import get_object_or_404,redirect
from django.urls import reverse
from urllib.parse import urlencode
from core.permissions import PLAN_ROLES,require_roles,require_planning_object
from apps.works.models import ProjectWork
from .models import GlobalPlanVersion,WorkMonthAllocation
from .work_selection import choices,resolve_checked,extend_allocation


def _include(result,work_id,selected):
    if work_id not in result:result[work_id]=None if selected is None else set(selected)
    elif result[work_id] is not None:
        if selected is None:result[work_id]=None
        else:result[work_id].update(selected)


def version_included(version):
    """Catalogue work/components already present in at least one GPR month."""
    result={}
    for work_id,selected in WorkMonthAllocation.objects.filter(version=version).values_list('work_id','selected_item_ids'):
        _include(result,work_id,None if not selected else selected)
    return result


def schedule_included(schedule):
    """Catalogue work/components already present in the current SMG."""
    result={}
    for source_id,metadata in schedule.entries.filter(kind='work').values_list('gpr_work_id','metadata'):
        metadata=metadata or {};work_id=source_id or metadata.get('gpr_source_work_id') or metadata.get('id')
        if not work_id:continue
        items={item.get('id') for item in metadata.get('items',[]) if item.get('id') is not None}
        valuation={item.get('id') for item in metadata.get('valuation_items',metadata.get('items',[])) if item.get('id') is not None}
        if source_id:
            reverse={int(local):int(source) for source,local in metadata.get('gpr_item_mapping',{}).items()}
            items={reverse.get(item,item) for item in items}
            valuation={reverse.get(item,item) for item in valuation}
        _include(result,int(work_id),None if not valuation or items>=valuation else items)
    return result


def quick_catalogue(user,construction_object):
    """Small, object-scoped catalog used by the in-plan work creator."""
    from apps.projects.models import Section
    from apps.works.models import ComplexObject,MeasurementUnit
    from .models import LoadProfile
    return {
        'object_id':construction_object.pk,
        'sections':list(Section.objects.filter(company=user.company,construction_object=construction_object).order_by('name','pk').values('id','name')),
        'complex_objects':list(ComplexObject.objects.filter(company=user.company,construction_object=construction_object,is_archived=False).order_by('name','pk').values('id','name','section_id')),
        'units':list(MeasurementUnit.objects.filter(company=user.company).order_by('symbol','pk').values('id','symbol','name')),
        'profiles':list(LoadProfile.objects.filter(company=user.company).order_by('name','pk').values('id','name')),
    }

class BranchForm(forms.Form):
    selection=forms.ChoiceField(label='Добавить объект, комплекс или работу')
    branch_selections=forms.MultipleChoiceField(required=False,widget=forms.MultipleHiddenInput)
    object_customized=forms.BooleanField(required=False,widget=forms.HiddenInput)
    months=forms.MultipleChoiceField(label='Месяцы',widget=forms.CheckboxSelectMultiple)
    def __init__(self,*args,version,user=None,**kwargs):
        super().__init__(*args,**kwargs)
        from .bulk_add import editable_months
        self.works=ProjectWork.objects.filter(company=version.company,section__construction_object=version.construction_object,merged_source__isnull=True)
        self.fields['selection'].choices=choices(self.works,user=user)
        self.fields['branch_selections'].choices=self.fields['selection'].choices
        self.fields['selection'].widget.attrs.update({'class':'form-select'})
        from .plan_workbench import catalogue_options
        self.catalogue_options=catalogue_options(self.works,self.fields['selection'].choices,version_included(version))
        self.quick_catalogue=quick_catalogue(user,version.construction_object) if user else {}

        self.fields['months'].choices=[(month.isoformat(),month.strftime('%m.%Y')) for month in editable_months(version)]


class ScheduleBranchForm(forms.Form):
    selection=forms.ChoiceField(label='Добавить объект, комплекс или работу')
    branch_selections=forms.MultipleChoiceField(required=False,widget=forms.MultipleHiddenInput)
    object_customized=forms.BooleanField(required=False,widget=forms.HiddenInput)
    def __init__(self,*args,schedule,user=None,**kwargs):
        super().__init__(*args,**kwargs)
        from .estimate_catalog import alternatives
        from .plan_workbench import catalogue_options
        works=alternatives(schedule)
        self.fields['selection'].choices=choices(works,include_construction_object=True,user=user)
        self.fields['branch_selections'].choices=self.fields['selection'].choices
        self.fields['selection'].widget.attrs.update({'class':'form-select'})
        self.catalogue_options=catalogue_options(works,self.fields['selection'].choices,schedule_included(schedule))
        self.quick_catalogue=quick_catalogue(user,schedule.construction_object) if user else {}


@login_required
@require_GET
@never_cache
def branch_options(request,kind,pk):
    """Return a fresh active catalogue so an already open plan cannot keep archived rows."""
    require_roles(request.user,PLAN_ROLES)
    if kind=='gpr':
        from .workspace_views import version_for
        version=version_for(request,pk)
        require_planning_object(request.user,version.construction_object_id)
        form=BranchForm(version=version,user=request.user)
    elif kind=='smg':
        from core.permissions import scope_queryset
        from .models import DailySchedule
        schedule=get_object_or_404(scope_queryset(DailySchedule.objects.all(),request.user),pk=pk)
        require_planning_object(request.user,schedule.construction_object_id)
        form=ScheduleBranchForm(schedule=schedule,user=request.user)
    else:raise Http404
    return JsonResponse({'options':form.catalogue_options})

@login_required
@transaction.atomic
def add_branch(request,pk):
    require_roles(request.user,PLAN_ROLES)
    from .workspace_views import version_for
    version=version_for(request,pk)
    require_planning_object(request.user,version.construction_object_id)
    if request.method!='POST':
        from django.http import HttpResponseNotAllowed
        return HttpResponseNotAllowed(['POST'])
    version=GlobalPlanVersion.objects.select_for_update().select_related('workspace').get(pk=version.pk)
    if version.status not in {'DRAFT','REJECTED'}:raise PermissionDenied('Состав меняется только в черновике.')
    form=BranchForm(request.POST,version=version,user=request.user)
    branch=[]
    try:
        if not form.is_valid():raise ValidationError('Выберите доступную позицию и месяцы.')
        branch=resolve_checked(form.works,form.cleaned_data['selection'],form.cleaned_data['branch_selections'],form.cleaned_data['object_customized'],user=request.user)
        from datetime import date
        with transaction.atomic():
            for work,selected in branch:
                for month in form.cleaned_data['months']:
                    row,created=WorkMonthAllocation.objects.get_or_create(company=version.company,version=version,work=work,month=date.fromisoformat(month),defaults={'selected_item_ids':selected})
                    if not created:extend_allocation(row,selected)
            version.snapshot={};version.save(update_fields=['snapshot'])
        messages.success(request,'Выбранная ветка добавлена. Существующие объёмы сохранены.')
    except ValidationError as exc:messages.error(request,'; '.join(exc.messages))
    if branch:
        params={'month':form.cleaned_data['months'][0],'focus_work':branch[0][0].pk}
        return redirect(reverse('planning:workspace_edit',args=[version.pk])+'?'+urlencode(params))
    return redirect('planning:workspace_edit',pk=version.pk)
