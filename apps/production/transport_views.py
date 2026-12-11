from calendar import monthrange
from datetime import date, timedelta
from urllib.parse import urlencode
from collections import defaultdict
from uuid import uuid4
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ObjectDoesNotExist,ValidationError,PermissionDenied
from django.core.paginator import Paginator
from core.fact_edit_window import can_edit_fact_day,require_fact_day,window_context
from django.db import transaction
from django.db.models import Q, F, Prefetch
from django.http import JsonResponse, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST, require_http_methods
from core.permissions import require_roles, role_code, scope_queryset
from apps.resources.models import Equipment
from apps.resources.equipment_units import UnitForm
from apps.personnel.models import Camp
from apps.projects.models import ConstructionObject, Project
from apps.works.models import ProjectWork, ProjectWorkItem
from .transport_models import EquipmentCampStay, EquipmentTransportEvent, EquipmentDayRecord, EquipmentDayAllocation, EquipmentTransportControl, CONDITIONS, USES
from . import transport as service

DATE_INPUT = forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'})


class Selector(forms.Form):
    construction_object = forms.ModelChoiceField(label='Строительный объект', queryset=ConstructionObject.objects.none(), required=True, empty_label='Выберите строительный объект')
    camp = forms.ModelChoiceField(label='Местонахождение', queryset=Camp.objects.none())
    date = forms.DateField(label='Дата', widget=DATE_INPUT)
    q = forms.CharField(label='Поиск техники', required=False, max_length=150, widget=forms.TextInput(attrs={'type':'search','placeholder':'Номер, VIN, название или модель'}))
    condition = forms.ChoiceField(label='Состояние', required=False, choices=[('', 'Все состояния'), *CONDITIONS])
    use = forms.ChoiceField(label='За день', required=False, choices=[('', 'Все отметки'), ('EMPTY', 'Не заполнено'), *USES])
    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        available_camps=service.camps_for(user)
        self.fields['construction_object'].queryset=scope_queryset(ConstructionObject.objects.filter(company=user.company,camp_links__camp__in=available_camps),user).distinct().order_by('name','pk')
        raw_object=self.data.get(self.add_prefix('construction_object')) if self.is_bound else self.initial.get('construction_object')
        self.fields['camp'].queryset = available_camps.filter(object_links__construction_object_id=raw_object).distinct() if str(raw_object or '').isdigit() else available_camps.none()
        for field in self.fields.values(): field.widget.attrs['class'] = 'form-select' if isinstance(field.widget, forms.Select) else 'form-control'


def target_choices(user, project, camp, day, current=(), resource_plans=None, construction_object=None):
    """Plans and previously recorded actual work, with a retained saved selection."""
    from .dispatch import plans
    from .models import DailyFact
    objects = scope_queryset(ConstructionObject.objects.filter(project=project,pk__in=camp.object_links.filter(company=user.company).values('construction_object_id')), user)
    if construction_object is not None:objects=objects.filter(pk=construction_object.pk)
    objects = list(objects.order_by('name', 'pk'))
    retained = [r for r in current if r.construction_object_id]
    known = {o.pk for o in objects};linked_ids=set(known)
    for row in retained:
        if row.construction_object_id not in known and scope_queryset(ConstructionObject.objects.all(),user).filter(pk=row.construction_object_id).exists():
            objects.append(row.construction_object); known.add(row.construction_object_id)
    default_object=construction_object if construction_object and construction_object.pk in known else None
    result = [('', 'Строительный объект целиком · без работы')]; mapping = {'': (default_object, None, None)}
    for obj in objects:
        planned, resources = plans(obj, day)
        if resource_plans is not None and obj.pk in linked_ids:
            resource_plans[obj.pk]=resources
        keys = set(planned)
        keys.update(DailyFact.objects.filter(company=user.company, project_work__section__construction_object=obj, date__lte=day).values_list('project_work_id','work_item_id'))
        keys.update(EquipmentDayRecord.objects.filter(company=user.company, construction_object=obj, date__lte=day).exclude(work=None).values_list('work_id','work_item_id'))
        keys.update((r.work_id,r.work_item_id) for r in retained if r.construction_object_id==obj.pk and r.work_id)
        works = {w.pk:w for w in ProjectWork.objects.filter(company=user.company, section__construction_object=obj, pk__in=[k[0] for k in keys]).select_related('section','complex_object')}
        items = {i.pk:i for i in ProjectWorkItem.objects.filter(company=user.company, pk__in=[k[1] for k in keys if k[1]])}
        group = [(f'object:{obj.pk}', 'Объект в целом · без привязки к работе')]
        mapping[f'object:{obj.pk}']=(obj,None,None)
        for work_id,item_id in sorted(keys,key=lambda k:((works[k[0]].name if k[0] in works else ''),k[1] or 0)):
            work=works.get(work_id);item=items.get(item_id)
            if not work or (work.kind=='COMPOSITE' and not item) or (item and item.project_work_id!=work.pk): continue
            token=f'work:{work.pk}:{item.pk if item else 0}'
            label=' → '.join(filter(None,[work.section.name,str(work.complex_object) if work.complex_object_id else '',work.name,item.name if item else '']))
            group.append((token,label));mapping[token]=(obj,work,item)
        result.append((obj.name,group))
    return result,mapping


class ActionForm(forms.Form):
    action = forms.ChoiceField(widget=forms.HiddenInput, choices=[('ARRIVAL','Приезд'),('DEPARTURE','Выезд'),('TRANSFER','Перевод'),('WRITEOFF','Списание'),('CONDITION','Состояние'),('DAY','Отметка за день')])
    equipment = forms.ModelMultipleChoiceField(label='Техника', queryset=Equipment.objects.none())
    target_camp = forms.ModelChoiceField(label='Местонахождение назначения', queryset=Camp.objects.none(), required=False)
    condition = forms.ChoiceField(label='Техническое состояние',choices=CONDITIONS,required=False,initial='READY')
    status = forms.ChoiceField(label='Работа за день',choices=[*USES,('CLEAR','Очистить отметку за день')],required=False,initial='WORKED')
    target = forms.ChoiceField(label='Где работала — объект / работа (необязательно)',required=False)
    repeat = forms.BooleanField(label='Повторить последнюю привязку к работе',required=False,help_text='Отметка «Работала» подтверждается за выбранный день. Прежний комментарий не копируется.')
    comment = forms.CharField(label='Примечание / причина (необязательно)',required=False,max_length=4000,widget=forms.Textarea(attrs={'rows':2}))
    signed = forms.CharField(widget=forms.HiddenInput)
    session = forms.UUIDField(widget=forms.HiddenInput,required=False)
    def __init__(self,*args,user,project,camp,day,current=(),load_targets=True,construction_object=None,**kwargs):
        super().__init__(*args,**kwargs)
        full_equipment=Equipment.objects.filter(company=user.company, merged_into__isnull=True).select_related('type__parent').order_by('type__name','plate_number','inventory_number','pk')
        selected=[]
        if self.is_bound:
            raw=self.data.getlist(self.add_prefix('equipment')) if hasattr(self.data,'getlist') else self.data.get(self.add_prefix('equipment'),[])
            if not isinstance(raw,(list,tuple)):raw=[raw]
            selected=[value for value in raw if str(value).isdigit()]
        self.fields['equipment'].queryset=full_equipment.filter(pk__in=selected)
        self.fields['equipment'].label_from_instance=lambda e:f'{e.plate_number or e.inventory_number or e.vin} · {e.type.parent.name if e.type.parent_id else e.type.name} · {e.name}'
        self.fields['equipment'].widget.attrs.update({'data-remote-search-url':reverse('production:transport_equipment_choices'),'data-remote-kind-field':'action','data-remote-object-field':'construction_object','data-remote-camp-field':'camp','data-remote-date-field':'date'})
        self.fields['target_camp'].queryset=service.camps_for(user).filter(is_active=True).exclude(pk=camp.pk)
        self.resource_plans={}
        options,self.targets=target_choices(user,project,camp,day,current,resource_plans=self.resource_plans,construction_object=construction_object) if load_targets else ([('','Строительный объект целиком · без работы')],{'':(construction_object,None,None)})
        self.fields['target'].choices=options
        for field in self.fields.values():
            field.widget.attrs['class']='form-check-input' if isinstance(field.widget,forms.CheckboxInput) else 'form-select' if isinstance(field.widget,forms.Select) else 'form-control'
            if isinstance(field.widget,forms.Select):field.widget.attrs['data-native-select']='1'
        self.fields['equipment'].widget.attrs['size']='8'
    def clean(self):
        data=super().clean()
        if len(data.get('equipment',()))>100:self.add_error('equipment','За один раз можно выбрать не более 100 машин.')
        if data.get('action')=='DAY' and not data.get('status'):self.add_error('status','Выберите отметку за день.')
        if data.get('action')=='CONDITION' and not data.get('condition'):self.add_error('condition','Выберите состояние.')
        return data


@login_required
@require_GET
def equipment_choices(request):
    require_roles(request.user,service.OPERATORS)
    object_id=request.GET.get('construction_object')
    if not str(object_id or '').isdigit() and str(request.GET.get('camp','')).isdigit():
        object_id=scope_queryset(ConstructionObject.objects.filter(company=request.user.company,camp_links__camp_id=request.GET.get('camp')),request.user).values_list('pk',flat=True).first()
    selector=Selector({'construction_object':object_id,'camp':request.GET.get('camp'),'date':request.GET.get('date')},user=request.user)
    if not selector.is_valid():return JsonResponse({'error':'Выберите доступное местонахождение и дату.'},status=400)
    camp,day=selector.cleaned_data['camp'],selector.cleaned_data['date'];service.authorize(request.user,camp,False)
    query=Equipment.objects.filter(company=request.user.company,is_active=True,merged_into__isnull=True).select_related('type__parent')
    action=request.GET.get('kind')
    if action=='ARRIVAL':
        occupied=service.present(request.user.company,day).values('equipment_id')
        disposed=EquipmentTransportEvent.objects.filter(company=request.user.company,kind='WRITEOFF',cancelled_at=None,date__lte=day).values('equipment_id')
        query=query.exclude(pk__in=occupied).exclude(pk__in=disposed)
    else:
        query=query.filter(pk__in=service.present(request.user.company,day).filter(camp=camp).values('equipment_id'))
    for term in ' '.join(request.GET.get('q','').split())[:150].split():
        query=query.filter(Q(name__icontains=term)|Q(plate_number__icontains=term)|Q(inventory_number__icontains=term)|Q(vin__icontains=term)|Q(brand_model__icontains=term)|Q(type__name__icontains=term)|Q(type__parent__name__icontains=term))
    page=Paginator(query.order_by('type__name','plate_number','inventory_number','pk'),50).get_page(request.GET.get('page'))
    def label(machine):return f'{machine.plate_number or machine.inventory_number or machine.vin} · {machine.type.parent.name if machine.type.parent_id else machine.type.name} · {machine.name}'
    return JsonResponse({'items':[{'id':machine.pk,'text':label(machine)} for machine in page.object_list],
        'page':page.number,'pages':page.paginator.num_pages,'total':page.paginator.count})


def _rows(user, camp, day, *, include_external=False):
    stays=list(service.present(user.company,day).filter(camp=camp).select_related('camp','equipment__type__parent__category','equipment__type__category','equipment__catalogue_group'))
    uat_allocations=EquipmentDayAllocation.objects.filter(source_kind='UAT').select_related(
        'uat_task__waybill__driver_1','uat_task__waybill__driver_2')
    records={r.equipment_id:r for r in EquipmentDayRecord.objects.filter(company=user.company,camp=camp,date=day).select_related('equipment__type__parent__category','equipment__type__category','equipment__catalogue_group','planning_type__category','construction_object','work','work_item','recorded_by').prefetch_related(Prefetch('allocations',queryset=uat_allocations,to_attr='uat_allocations'))}
    machines={stay.equipment_id:stay.equipment for stay in stays}
    if include_external:machines.update({pk:r.equipment for pk,r in records.items()})
    locations={stay.equipment_id:stay for stay in stays}
    if include_external:
        locations.update({stay.equipment_id:stay for stay in service.present(user.company,day).filter(equipment_id__in=machines).select_related('camp')})
    controls={c.equipment_id:c for c in EquipmentTransportControl.objects.filter(company=user.company,equipment_id__in=machines).select_related('locked_by')}
    rows=[];conditions=service.conditions_for(user.company,machines,[day])
    for machine in machines.values():
        record=records.get(machine.pk);control=controls.get(machine.pk);stay=locations.get(machine.pk)
        uat_waybills=[];uat_drivers=[];seen_waybills=set();seen_drivers=set()
        for allocation in record.uat_allocations if record else ():
            try:bill=allocation.uat_task.waybill
            except ObjectDoesNotExist:continue
            for number in (1,2):
                employee=getattr(bill,f'driver_{number}')
                name=getattr(bill,f'driver_{number}_name')
                if not employee and not name:continue
                key=('employee',employee.pk) if employee else ('name',' '.join(name.split()).casefold())
                if key in seen_drivers:continue
                seen_drivers.add(key)
                label=name or employee.display_name
                if not employee:label+=' · '+getattr(bill,f'get_driver_{number}_status_display')()
                uat_drivers.append({'employee':employee,'label':label})
            if bill.pk in seen_waybills:continue
            seen_waybills.add(bill.pk)
            query=urlencode({'from':bill.document_date.isoformat(),'to':bill.document_date.isoformat(),'focus':bill.pk})
            uat_waybills.append({'number':bill.number or bill.source_id,'url':reverse('accounts:uat_waybills')+'?'+query+'#uat-waybill-'+str(bill.pk)})
        condition=conditions[machine.pk,day];status=record.status if record else ''
        owner=control.locked_by if control and control.expires_at and control.expires_at>timezone.now() else None
        actual=machine.type.parent if machine.type.parent_id else machine.type
        rows.append({'machine':machine,'stay':stay,'record':record,'condition':condition,'condition_label':dict(CONDITIONS).get(condition,'Не указано'),
            'at_camp':bool(stay and stay.camp_id==camp.pk),'whereabouts':'Местонахождение: '+stay.camp.name if stay else 'Нахождение в местонахождении не оформлено',
            'status':status,'status_label':dict(USES).get(status,'Не заполнено'),'owner':owner,
            'planning_type':record.planning_type if include_external and record and record.planning_type_id else actual,'actual_planning_type':actual,
            'uat_waybills':uat_waybills,'uat_drivers':uat_drivers,
            'target':f'work:{record.work_id}:{record.work_item_id or 0}' if record and record.work_id else f'object:{record.construction_object_id}' if record and record.construction_object_id else '',
            'details_url':reverse('production:transport_details',args=[machine.pk])+'?'+urlencode({'camp':camp.pk,'date':str(day)}),
            'history_url':reverse('production:transport_history',args=[machine.pk])})
    from apps.resources.group_order import machine_order
    return sorted(rows,key=lambda row:machine_order(row['machine']))


def _summary(rows):
    groups={}
    for row in rows:
        group=groups.setdefault(row['planning_type'].pk,{'type':row['planning_type'].name,'total':0,'WORKED':0,'IDLE':0,'EMPTY':0,'REPAIR':0,'SCRAP':0,'UNKNOWN':0})
        group['total']+=1
        group[row['status'] or 'EMPTY']+=1
        if row['condition']!='READY':group[row['condition'] or 'UNKNOWN']+=1
    return list(groups.values())


def _smg_equipment_context(request, project, construction_object, camp, day):
    """Embed the canonical SMG equipment report for an object served by this camp."""
    objects = scope_queryset(ConstructionObject.objects.filter(
        project=project,pk__in=camp.object_links.filter(company=request.user.company).values('construction_object_id'),
    ), request.user).distinct().order_by('name', 'pk')
    selected = objects.filter(pk=construction_object.pk).first()
    links = []
    for obj in objects:
        query = {'construction_object': obj.pk, 'camp': camp.pk, 'date': day.isoformat(), 'tab': 'smg'}
        if request.GET.get('by_day') == '1':
            query['by_day'] = '1'
        links.append({'object': obj, 'active': bool(selected and obj.pk == selected.pk), 'url': '?' + urlencode(query)})
    if selected is None:return {'smg_objects': links}
    from .smg_period_report import build
    from .report_grouping import day_matrix
    report = build(selected, day, request.GET.get('schedule'), equipment_only=True, include_fuel=False)
    report['show_days'] = request.GET.get('by_day') == '1'
    if report['show_days']:report['day_matrix'] = day_matrix(report)
    query = {'construction_object': selected.pk, 'date': day.isoformat(), 'scope': 'period',
             'equipment_only': '1', 'include_fuel': '0'}
    if report['schedule']:query['schedule'] = report['schedule'].pk
    if report['show_days']:query['by_day'] = '1'
    report['export_url'] = reverse('production:smg_period_export') + '?' + urlencode(query)
    report.update(smg_objects=links, smg_object=selected,
        smg_full_url=reverse('production:equipment_report') + '?' + urlencode({**query, 'equipment_only': '0'}))
    return report


def _excel(camp,day,rows):
    from io import BytesIO
    from openpyxl import Workbook
    from openpyxl.styles import Font,PatternFill
    workbook=Workbook();ws=workbook.active;ws.title='Техника за день'
    ws.append(['Дата','Местонахождение','Техника для планирования','Название','Госномер','Инвентарный номер','VIN','Состояние','За день','Объект','Работа','Работа в комплексе','Комментарий','Кто внёс','Фактический тип','Нахождение'])
    for row in rows:
        m=row['machine'];r=row['record']
        values=[day.isoformat(),camp.name,row['planning_type'].name,m.name,m.plate_on(day),m.inventory_number,m.vin,row['condition_label'],row['status_label'],r.construction_object.name if r and r.construction_object_id else '',r.work.name if r and r.work_id else '',r.work_item.name if r and r.work_item_id else '',r.comment if r else '',(r.recorded_by.get_full_name() or r.recorded_by.username) if r and r.recorded_by_id else '',row['actual_planning_type'].name,row['whereabouts']]
        ws.append(values)
        for cell in ws[ws.max_row]:
            if isinstance(cell.value,str):cell.data_type='s'
    for cell in ws[1]:cell.font=Font(bold=True,color='FFFFFF');cell.fill=PatternFill('solid',fgColor='087F99')
    ws.freeze_panes='D2';ws.auto_filter.ref=ws.dimensions
    for col in ws.columns:ws.column_dimensions[col[0].column_letter].width=min(60,max(14,max(len(str(c.value or '')) for c in col)+2))
    from .transport_details_models import EquipmentDayDetails,DETAIL_FIELDS
    from django.db.models import OuterRef,Subquery
    ids=[r['machine'].pk for r in rows]
    details=EquipmentDayDetails.objects.filter(company=camp.company,equipment_id__in=ids,date__lte=day)
    latest=EquipmentDayDetails.objects.filter(company=camp.company,equipment_id=OuterRef('equipment_id'),date__lte=day).order_by('-date','-pk').values('pk')[:1]
    notes=workbook.create_sheet('Ремонт и обслуживание');notes.append(['Дата сведений','Машина','Местонахождение',*[label for name,label in DETAIL_FIELDS]])
    for detail in details.filter(pk=Subquery(latest)).select_related('equipment','camp'):
        notes.append([detail.date.isoformat(),str(detail.equipment),detail.camp.name,*[str(getattr(detail,name)) if hasattr(getattr(detail,name),'_meta') else getattr(detail,'get_repair_stage_display')() if name=='repair_stage' else getattr(detail,name) for name,label in DETAIL_FIELDS]])
        for cell in notes[notes.max_row]:
            if isinstance(cell.value,str):cell.data_type='s'
    notes.freeze_panes='D2';notes.auto_filter.ref=notes.dimensions
    for col in notes.columns:notes.column_dimensions[col[0].column_letter].width=30
    out=BytesIO();workbook.save(out)
    response=HttpResponse(out.getvalue(),content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition']=f'attachment; filename="transport-{day.isoformat()}.xlsx"'
    return response


@login_required
@require_http_methods(['GET','POST'])
def board(request, area='work'):
    require_roles(request.user,service.OPERATORS if request.method=='POST' else service.READERS)
    raw=request.POST if request.method=='POST' else request.GET
    default_camp=service.camps_for(request.user).filter(is_active=True).first() or service.camps_for(request.user).first()
    available_objects=scope_queryset(ConstructionObject.objects.filter(company=request.user.company,camp_links__camp__in=service.camps_for(request.user)),request.user).distinct().order_by('name','pk')
    default_object=available_objects.filter(camp_links__camp=default_camp).first() if default_camp else available_objects.first()
    raw_values=raw.dict()
    if str(raw_values.get('construction_object','')).isdigit() and not available_objects.filter(pk=raw_values['construction_object']).exists():
        raw_values.pop('construction_object',None)
    if not raw_values.get('construction_object') and str(raw_values.get('camp','')).isdigit():
        inferred=available_objects.filter(camp_links__camp_id=raw_values['camp'])
        # Compatibility with links saved before the selector became object-first.
        if str(raw_values.get('project','')).isdigit():inferred=inferred.filter(project_id=raw_values['project'])
        inferred=inferred.first()
        if inferred:raw_values['construction_object']=str(inferred.pk)
    selector_data={**{'construction_object':str(default_object.pk) if default_object else '', 'camp':str(default_camp.pk) if default_camp else '', 'date':timezone.localdate().isoformat()},**raw_values}
    raw_object=selector_data.get('construction_object','')
    if str(raw_object).isdigit():
        linked_camps=service.camps_for(request.user).filter(object_links__construction_object_id=raw_object).distinct()
        if not str(selector_data.get('camp','')).isdigit() or not linked_camps.filter(pk=selector_data.get('camp')).exists():
            first=linked_camps.first();selector_data['camp']=str(first.pk) if first else ''
    selector=Selector(selector_data,user=request.user)
    default_tab='state' if area=='maintenance' else 'day'
    tab=request.GET.get('tab',default_tab)
    if tab not in {'day','state','calendar','events','report','smg'}:tab=default_tab
    transport_area='maintenance' if tab in {'state','events'} else 'work'
    transport_route='production:transport_maintenance' if transport_area=='maintenance' else 'production:transport_board'
    day_view='list' if request.GET.get('view')=='list' else 'plan'
    from core.permissions import EQUIPMENT_CATALOG_READ_ROLES
    context={'can_view_catalogue':role_code(request.user) in EQUIPMENT_CATALOG_READ_ROLES,'day_view':day_view,'selector':selector,'editable':role_code(request.user) in service.OPERATORS,'tab':tab,'can_create':role_code(request.user) in service.OPERATORS,
        'transport_area':transport_area,'transport_work_url':reverse('production:transport_board'),'transport_maintenance_url':reverse('production:transport_maintenance')}
    if not selector.is_valid():return render(request,'production/transport_board.html',context,status=400 if raw else 200)
    construction_object,camp,day=selector.cleaned_data['construction_object'],selector.cleaned_data['camp'],selector.cleaned_data['date'];project=construction_object.project;service.authorize(request.user,camp,False)
    context.update(window_context(request.user,day))
    context['editable']=context['editable'] and context['fact_day_editable']
    if request.method=='POST':
        try:require_fact_day(request.user,day)
        except ValidationError as exc:raise PermissionDenied('; '.join(exc.messages))
    rows=_rows(request.user,camp,day,include_external=tab=='day' and day_view=='plan');current=[r['record'] for r in rows if r['record']]
    form=ActionForm(request.POST if request.method=='POST' else None,user=request.user,project=project,construction_object=construction_object,camp=camp,day=day,current=current,load_targets=tab=='day' or request.method=='POST' and request.POST.get('action')=='DAY',initial={'signed':service.snapshot(request.user,camp,day),'session':uuid4()})
    if request.method=='POST' and form.is_valid():
        values=form.cleaned_data;common={'signed':values['signed'],'session':values['session'],'comment':values['comment']};ids=list(values['equipment'].values_list('pk',flat=True))
        try:
            action=values['action']
            if action=='DAY':
                obj,work,item=form.targets[values['target']]
                count=service.save_day(request.user,camp,day,ids,values['status'],project=project,construction_object=obj,work=work,work_item=item,repeat=values['repeat'],**common)
            elif action=='CONDITION':count=service.set_condition(request.user,camp,day,ids,values['condition'],**common)
            else:count=service.move(request.user,camp,day,ids,action,target=values['target_camp'],condition=values['condition'] or 'READY',**common)
            messages.success(request,f'Сохранено машин: {count}.')
            return redirect(reverse(transport_route)+'?'+urlencode({'construction_object':construction_object.pk,'camp':camp.pk,'date':str(day),'tab':tab,'view':day_view}))
        except ValidationError as exc:form.add_error(None,ValidationError('; '.join(exc.messages)))
    data=selector.cleaned_data
    filtered=[r for r in rows if (not data['condition'] or r['condition']==data['condition']) and (tab=='state' or not data['use'] or ((r['status'] or 'EMPTY')==data['use'])) and all(term.casefold() in ' '.join(str(value or '') for value in [r['machine'],r['machine'].vin,r['machine'].inventory_number,r['machine'].brand_model,r['planning_type'].name]).casefold() for term in data['q'].split())]
    if request.GET.get('export')=='xlsx':return _excel(camp,day,filtered)
    from .transport_inline import prepare_rows
    from .transport_details_models import DETAIL_FIELDS
    from .transport_detail_values import ROSTER_DETAIL_FIELDS,REPAIR_FIELD_GROUPS
    from django.core.paginator import Paginator
    if tab=='day' and day_view=='plan':
        from .transport_planning import add_group_totals,day_types
        from .equipment_pool import prepare as equipment_pool
        pool=equipment_pool(request.user.company,camp,day) if context['editable'] else []
        context['machine_pool']=pool
        type_rows=day_types(request.user.company,filtered,form.resource_plans,query=data['q'])
        planned=add_group_totals([item for item in type_rows if item['in_plan']])
        outside=[item for item in type_rows if not item['in_plan']]
        outside_facts=add_group_totals([item for item in outside if item['rows']])
        outside_options={item['type']:{'id':item['type'],'name':item['type_name']} for item in pool if item['type'] not in {t['id'] for t in type_rows if t['in_plan']}}
        page=Paginator(planned,25).get_page(request.GET.get('page'))
        outside_page=Paginator(outside_facts,25).get_page(request.GET.get('outside_page'))
        context.update(planning_types=list(page.object_list),outside_fact_types=list(outside_page.object_list),outside_page=outside_page,
            outside_fact_count=sum(len(item['rows']) for item in outside_facts),
            outside_choices=sorted(outside_options.values(),key=lambda item:item['name'].casefold()))
        outside_params=request.GET.copy();outside_params.pop('outside_page',None)
        context['outside_query']=outside_params.urlencode()
        display_rows=[row for item in [*context['planning_types'],*context['outside_fact_types']] for row in item['rows']]

    else:
        page=Paginator(filtered,50).get_page(request.GET.get('page'))
        display_rows=list(page.object_list)
    context['edit_day'] = context['editable'] and tab == 'day' and day_view == 'plan'
    context['edit_condition'] = context['editable'] and (tab == 'state' or day_view == 'list')
    context['roster_readonly'] = tab == 'day' and day_view == 'list'
    if context['tab'] in {'day','state'}:
        prepare_rows(request.user,camp,day,display_rows,context['editable'])
        for row in display_rows:
            if context['edit_day']:row['target_widget']=forms.Select(choices=form.fields['target'].choices,attrs={'class':'form-select form-select-sm','data-detail-field':'target','aria-label':'Объект / работа: '+str(row['machine'])}).render('target-'+str(row['machine'].pk),row['target'])
            details=row['details_form']
            details['comment'].label='Примечание по ремонту'
            row['visible_details']=[details[name] for name in (('in_gpr',) if tab=='state' else ROSTER_DETAIL_FIELDS)]
            if context['roster_readonly']:
                row['roster_reference'] = []
                for field in row['visible_details']:
                    value = getattr(details.instance, field.name, None)
                    if field.name == 'in_gpr':
                        value = 'Да' if value is True else 'Нет' if value is False else 'Неизвестно'
                    elif details.instance.date != day:
                        value = None
                    elif value:
                        value = field.field.label_from_instance(value)
                    row['roster_reference'].append({'label': field.label, 'value': value or '—', 'source': field.source_value})
            row['repair_groups']=[{'title':title,'fields':[details[name] for name in names]} for title,names in REPAIR_FIELD_GROUPS]
    view_links=[]
    for value,label in [('plan','По технике для планирования'),('list','Список техники')]:
        params=request.GET.copy();params['view']=value;params['tab']='day';params.pop('page',None)
        view_links.append({'value':value,'label':label,'url':'?'+params.urlencode()})
    context['day_view_links']=view_links
    context.update(detail_columns=[label for name,label in DETAIL_FIELDS if name in (('in_gpr',) if tab=='state' else ROSTER_DETAIL_FIELDS)],page_obj=page,filtered_count=len(planned) if tab=='day' and day_view=='plan' else len(filtered))
    new_form=NewMachineForm(company=request.user.company,prefix='new-machine')
    new_form.fields.pop('site_name',None);new_form.fields.pop('is_active',None)
    context['new_machine_form']=new_form
    context.update(project=project,construction_object=construction_object,camp=camp,day=day,rows=display_rows,summary=_summary([r for r in rows if r['at_camp']]),action_form=form,conditions=CONDITIONS,uses=USES,
        total=len(rows),unknown=sum(r['condition'] not in {'READY','REPAIR','SCRAP'} for r in rows),ready=sum(r['condition']=='READY' for r in rows),worked=sum(r['status']=='WORKED' for r in rows),idle=sum(r['status']=='IDLE' for r in rows),
        missing=sum(not r['status'] for r in rows),repair=sum(r['condition']=='REPAIR' for r in rows),scrap=sum(r['condition']=='SCRAP' for r in rows),
        query=urlencode({'construction_object':construction_object.pk,'camp':camp.pk,'date':str(day),'view':day_view}),export_query=urlencode({'construction_object':construction_object.pk,'camp':camp.pk,'date':str(day),'q':data['q'],'condition':data['condition'],'use':data['use'],'tab':tab,'view':day_view}),error_open=request.method=='POST',can_create=role_code(request.user) in service.OPERATORS)
    from .dispatch import project_equipment_totals
    context['project_actual']=project_equipment_totals(request.user.company,project,day)
    if tab not in {'day','smg'}:
        from apps.resources.transport_import_models import TransportImportRow
        context['import_errors']=TransportImportRow.objects.filter(company=request.user.company,status='PENDING',batch__applied_at__isnull=False).count()
    if tab=='smg':context.update(_smg_equipment_context(request,project,construction_object,camp,day))
    if tab=='events':context['events']=EquipmentTransportEvent.objects.filter(company=request.user.company).filter(Q(from_camp=camp)|Q(to_camp=camp)).filter(date__lte=day).select_related('equipment','from_camp','to_camp','recorded_by','cancelled_by')[:100]
    if context['tab']=='calendar':
        start=day.replace(day=1);end=day.replace(day=monthrange(day.year,day.month)[1]);days=[start+timedelta(days=i) for i in range(end.day)]
        stays=list(EquipmentCampStay.objects.filter(company=request.user.company,camp=camp,cancelled_at=None,arrived_on__lte=end).filter(Q(departed_on=None)|Q(departed_on__gt=start)).exclude(departed_on=F('arrived_on')).select_related('equipment__type__parent'))
        machines={s.equipment_id:s.equipment for s in stays};records={(r.equipment_id,r.date):r for r in EquipmentDayRecord.objects.filter(company=request.user.company,camp=camp,date__range=(start,end))}
        calendar=[]
        conditions=service.conditions_for(request.user.company,machines,days)
        for machine in sorted(machines.values(),key=lambda m:str(m)):
            cells=[]
            for date_value in days:
                inside=any(s.equipment_id==machine.pk and s.arrived_on<=date_value and (s.departed_on is None or s.departed_on>date_value) for s in stays)
                state=conditions[machine.pk,date_value] if inside else '';record=records.get((machine.pk,date_value))
                code= ('✓' if record.status=='WORKED' else 'П') if inside and record else {'READY':'—','REPAIR':'Р','SCRAP':'З'}.get(state,'?') if inside else '·'
                if date_value>timezone.localdate() and not record and state=='READY':code='·'
                cells.append({'date':date_value,'code':code,'state':state,'status':record.status if record else ''})
            calendar.append({'machine':machine,'cells':cells})
        context.update(calendar=calendar,dates=days)
    return render(request,'production/transport_board.html',context,status=400 if request.method=='POST' else 200)


@login_required
@require_POST
def claims(request):
    require_roles(request.user,service.OPERATORS)
    camp=get_object_or_404(service.camps_for(request.user),pk=request.POST.get('camp'))
    try:
        day=date.fromisoformat(request.POST.get('date',''));ids=[int(value) for value in request.POST.getlist('equipment')]
        owners=service.claim(request.user,camp,day,ids,request.POST.get('action'),request.POST.get('session'),purpose=request.POST.get('purpose','movement'))
        return JsonResponse({'owners':owners})
    except (ValueError,TypeError,ValidationError) as exc:return JsonResponse({'error':'; '.join(exc.messages) if isinstance(exc,ValidationError) else 'Неверная дата или техника.'},status=409)


@login_required
@require_http_methods(['GET','POST'])
def history(request,pk):
    require_roles(request.user,service.OPERATORS if request.method=='POST' else service.READERS)
    machine=get_object_or_404(Equipment.objects.filter(company=request.user.company),pk=pk)
    visible=service.camps_for(request.user)
    events=machine.transport_events.filter(Q(from_camp__in=visible)|Q(to_camp__in=visible)).select_related('from_camp','to_camp','recorded_by','cancelled_by')
    if role_code(request.user) not in {'ADMIN','CEO'} and not events.exists() and not machine.transport_days.filter(company=request.user.company,camp__in=visible).exists():
        from django.http import Http404
        raise Http404('История техники недоступна.')
    error=''
    if request.method=='POST':
        event=get_object_or_404(events,pk=request.POST.get('event'))
        try:
            service.cancel_event(request.user,event,request.POST.get('reason',''),signed=request.POST.get('signed'),session=request.POST.get('session'))
            messages.success(request,'Ошибочная запись отменена. История сохранена.');return redirect('production:transport_history',pk=machine.pk)
        except ValidationError as exc:error='; '.join(exc.messages)
    event_rows=[]
    for event in events[:150]:
        camp=event.to_camp or event.from_camp
        event_rows.append({'event':event,'signed':service.snapshot(request.user,camp,event.date) if camp else '', 'can_cancel': can_edit_fact_day(request.user,event.date) and all(visible.filter(pk=value).exists() for value in [event.from_camp_id,event.to_camp_id] if value)})
    days=machine.transport_days.filter(camp__in=visible).select_related('camp','construction_object','work','work_item','recorded_by').order_by('-date')[:150]
    return render(request,'production/transport_history.html',{'machine':machine,'event_rows':event_rows,'days':days,'editable':role_code(request.user) in service.OPERATORS,'error':error})


class NewMachineForm(UnitForm):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.fields.pop('name')
        model_id=self.data.get(self.add_prefix('model')) if self.is_bound else self.initial.get('model')
        if model_id and str(model_id).isdigit():
            selected=self.fields['model'].queryset.filter(pk=model_id).first()
            if selected:self.fields['brand_model'].disabled=True;self.initial['brand_model']=selected.brand_model or selected.name
        self.fields['type'].queryset=self.fields['type'].queryset.filter(Q(is_active=True)|Q(catalogue_review__status='PENDING')).exclude(catalogue_review__status__in=['REJECTED','REPLACED'])
        self.fields['type'].label_from_instance=lambda row:row.name+(' · На проверке' if not row.is_active else '')
    def clean(self):
        data=super().clean()
        selected=data.get('model') or data.get('type')
        if data.get('model'):data['brand_model']=data['model'].brand_model or data['model'].name
        if selected:self.instance.name=(selected.brand_model if selected.parent_id else '') or data.get('brand_model') or selected.name
        return data
    receive=forms.BooleanField(label='Сразу оформить приезд в выбранное местонахождение',required=False,initial=True)
    condition=forms.ChoiceField(label='Техническое состояние при приезде',choices=CONDITIONS,initial='READY')


@login_required
@require_http_methods(['GET','POST'])
def create_machine(request):
    require_roles(request.user,service.OPERATORS)
    camp=get_object_or_404(service.camps_for(request.user),pk=request.POST.get('camp',request.GET.get('camp')))
    try:day=date.fromisoformat(request.POST.get('date',request.GET.get('date','')))
    except ValueError:day=timezone.localdate()
    ajax=request.headers.get('Accept')=='application/json'
    form=NewMachineForm(request.POST if request.method=='POST' else None,company=request.user.company,prefix='new-machine' if ajax else None)
    # Transport creates a physical machine; planning catalogues remain managed separately.
    form.fields.pop('site_name',None);form.fields.pop('is_active',None)
    if request.method=='POST' and form.is_valid():
        try:
            with transaction.atomic():
                service.authorize(request.user,camp)
                machine=form.save()
                if form.cleaned_data['receive']:
                    service.move(request.user,camp,day,[machine.pk],'ARRIVAL',condition=form.cleaned_data['condition'],signed=service.snapshot(request.user,camp,day))
                service.audit(request.user,machine,'CREATE',{'equipment':machine.pk,'received':form.cleaned_data['receive']})
                from apps.resources.models import CatalogueReviewRequest
                from apps.resources.catalogue_tasks import sync_task
                proposal=CatalogueReviewRequest.objects.create(company=request.user.company,kind='machine',machine=machine,created_by=request.user,origin_label='Транспорт · '+camp.name)
                sync_task(proposal)
            if ajax:return JsonResponse({'saved':True,'id':machine.pk,'received':form.cleaned_data['receive'],'review':'PENDING','request':proposal.pk})
            messages.success(request,'Машина добавлена в справочник'+(' и добавлена в местонахождение.' if form.cleaned_data['receive'] else '. Приезд можно оформить позднее.'))
            return redirect(reverse('production:transport_board')+'?'+urlencode({'camp':camp.pk,'date':str(day)}))
        except ValidationError as exc:form.add_error(None,ValidationError('; '.join(exc.messages)))
    if ajax:return JsonResponse({'errors':form.errors},status=400)
    return render(request,'production/transport_create.html',{'form':form,'camp':camp,'day':day},status=400 if request.method=='POST' else 200)
