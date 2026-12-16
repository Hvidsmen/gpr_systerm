"""Month columns over the existing GPR allocations; no second planning store."""
import json
from copy import deepcopy
from collections import defaultdict
from decimal import Decimal,ROUND_CEILING
from hashlib import sha256
from django.core.exceptions import ValidationError,PermissionDenied
from django.db import transaction
from core.sqlite_busy import retry_sqlite_busy
from core.permissions import role_codes,require_planning_object
from .models import GlobalPlanVersion,WorkMonthAllocation,ResourceMonthAllocation
from .workspace_forms import WorkAllocationForm,ResourceAllocationForm
from .bulk_add import editable_months

ZERO=Decimal(0)


def rounded_period_average(values,count):
    """Display resource levels as a whole-number average across the period."""
    if not count:return ZERO
    return (sum(values,ZERO)/Decimal(count)).to_integral_value(rounding=ROUND_CEILING)


def identity(row):
    values=['work',row.work_id] if isinstance(row,WorkMonthAllocation) else [row.kind,row.brigade_id,row.equipment_type_id,row.equipment_number,row.fuel_type,row.equipment_ref]
    return sha256(json.dumps(values).encode()).hexdigest()


def permissions(user,version):
    mutable=version.status in {'DRAFT','REJECTED'} and not version.workspace.is_archived
    works=mutable and bool(role_codes(user) & {'ADMIN','PLANNER'})
    resources=False
    if mutable:
        from .formation_access import can_edit_any_resource
        resources=can_edit_any_resource(user,version)
    return works,resources


def allocations(version):
    from django.db.models import Prefetch
    from apps.works.models import ProjectWork
    from apps.resources.models import Brigade, EquipmentType
    # Share catalogue records across months instead of rebuilding each for every allocation.
    works=version.work_allocations.select_related('load_profile').prefetch_related(
        Prefetch('work',queryset=ProjectWork.objects.select_related('section','complex_object').prefetch_related('items')))
    resources=version.resource_allocations.prefetch_related(
        Prefetch('brigade',queryset=Brigade.objects.select_related('group')),
        Prefetch('equipment_type',queryset=EquipmentType.objects.select_related('category','parent__category')))
    return list(works),list(resources)


def item_values(row):
    return {str(item.pk):Decimal(str(row.item_quantities.get(str(item.pk),(row.quantity*item.quantity_per_unit).quantize(Decimal('.000001'))))) for item in row.work.items.all() if not row.selected_item_ids or item.pk in row.selected_item_ids}


def matrix(user,version):
    from apps.resources.group_order import order_key
    labor_group_order=order_key(version.company)
    equipment_group_order=order_key(version.company,'equipment')
    from .resource_group_totals import equipment_group
    months=editable_months(version);can_work,can_resource=permissions(user,version)
    from .formation_access import resource_permission_checker
    resource_allowed=resource_permission_checker(user,version)
    works,resources=allocations(version);buckets={};sections=[]
    from .resource_catalogue_links import catalogue_links
    catalogue=catalogue_links(version.company,resources)
    from .table_resource_crew import monthly_crew_brigades
    crew_brigades = monthly_crew_brigades(version.company, resources)
    from .plan_finance import gpr_finances,prices_for,total
    prices = prices_for(version.company, {row.work_id for row in works})
    finance=gpr_finances(version,works,prices=prices)
    for row in works+resources:
        key=identity(row);bucket=buckets.setdefault(key,{'source':row,'months':{}});bucket['months'][row.month]=row
    groups=defaultdict(lambda:defaultdict(list))
    for key,bucket in buckets.items():
        source=bucket['source'];iswork=isinstance(source,WorkMonthAllocation);kind='work' if iswork else source.kind
        cells_by_month=bucket['months'];selected=set();full=False
        if iswork:
            work=source.work
            for allocation in cells_by_month.values():
                if not allocation.selected_item_ids:full=True
                selected.update(allocation.selected_item_ids)
            items=list(work.items.all());included=[i for i in items if full or i.pk in selected]
            fields=[('quantity','Объём · '+work.unit,None)] if work.kind!='COMPOSITE' else [('ready','Готовые комплексы · '+work.unit,None)]+[('item:'+str(i.pk),i.name+' · '+i.unit,i) for i in included]
            group=' → '.join([work.section.name,work.complex_object.name if work.complex_object_id else 'Самостоятельные работы'])
            label=work.name
        else:
            group=source.brigade.group.name if kind=='labor' and source.brigade.group_id else 'Без группы' if kind=='labor' else equipment_group(source.equipment_type,version.company)[0] if kind=='equipment' else 'Общие ресурсы объекта'
            label=str(source.brigade if kind=='labor' else source.equipment_type if kind=='equipment' else source.get_fuel_type_display())
            if source.equipment_number:label+=' · '+source.equipment_number
            fields=[('count','Средняя численность · чел.' if kind=='labor' else 'Среднее количество · ед.',None)] if kind!='fuel' else [('liters','Расход · л',None),('balance','Остаток · л',None)]
        entry={'norms':json.dumps({str(i.pk):str(i.quantity_per_unit) for i in items}) if iswork and work.kind=='COMPOSITE' else '{}','fractional':bool(iswork and work.allow_fractional),'key':key,'source':source.pk,'kind':'work' if iswork else 'resource','label':label,'measures':[]}
        if not iswork:
            entry['can_delete']=resource_allowed(source.kind,source.brigade,'delete')
            entry['crew_linked']=source.kind=='labor' and source.brigade_id in crew_brigades
            resource_id=source.brigade_id if kind=='labor' else source.equipment_type_id if kind=='equipment' else None
            entry.update(catalogue(kind,resource_id))
        if iswork:
            from types import SimpleNamespace
            from .plan_workbench import locate_work
            located=SimpleNamespace(metadata={'id':work.pk,'kind':work.kind,'unit':work.unit,
                'catalog_item_count':len(items)},label=label)
            locate_work(located,work,items=items,prices=prices[work.pk])
            entry.update(vars(located))
            entry['incomplete']=work.kind=='COMPOSITE' and len(included)<len(items)
            entry['finance']=total(finance[r.pk] for r in cells_by_month.values())
        if iswork and work.kind=='COMPOSITE':
            by_month={month:item_values(row) for month,row in cells_by_month.items()}
        for field,caption,item in fields:
            measure={'field':field,'caption':caption,'item_id':item.pk if item else '', 'norm':item.quantity_per_unit if item else '', 'cells':[],'step':'0.000001' if item else '1' if field=='count' else '0.001' if iswork else '0.01'}
            for month in months:
                row=cells_by_month.get(month)
                if iswork:
                    allowed=can_work and field!='ready'
                else:
                    allowed=can_resource and resource_allowed(source.kind,source.brigade) and field!='ready'
                if item and row and row.selected_item_ids and item.pk not in row.selected_item_ids:allowed=False;value=None
                elif row:value=by_month[month].get(str(item.pk),ZERO) if item else row.quantity if iswork else getattr(row,field)
                else:value=None
                measure['cells'].append({'month':month,'value':value,'id':row.pk if row else '', 'revision':row.updated_at.isoformat() if row else 'missing','editable':allowed})
            values=[Decimal(str(cell['value'])) for cell in measure['cells'] if cell['value'] is not None]
            resource_level=field=='count' and kind in {'labor','equipment'}
            # Monthly people and equipment values are levels, not additive
            # volumes. Their period value is the rounded-up monthly average.
            measure['total']=None if field=='balance' else rounded_period_average(values,len(measure['cells'])) if resource_level else sum(values,ZERO)
            measure['total_mode']='average' if resource_level else 'sum'
            measure['total_editable']=field!='ready' and any(cell['editable'] for cell in measure['cells']) and (iswork or kind in {'labor','equipment'})
            entry['measures'].append(measure)
        groups[kind][group].append(entry)
    for kind,title in [('work','Работы'),('labor','Должности'),('equipment','Техника'),('fuel','ГСМ')]:
        order=labor_group_order if kind=='labor' else equipment_group_order if kind=='equipment' else lambda name:(name.casefold(),)
        sections.append({'kind':kind,'label':title,'groups':[{'label':name,'entries':sorted(entries,key=lambda e:(e['label'].casefold(),e['key']))} for name,entries in sorted(groups[kind].items(),key=lambda x:order(x[0]))]})
    # Shared assignments retain their own dates and appear once, as read-only rows.
    from .work_resources import owner_rows,expand
    from calendar import monthrange
    from apps.resources.models import Brigade,EquipmentType
    from .resource_group_totals import labor_groups,equipment_groups
    assignments=list(owner_rows(version))
    if assignments:
        labor_labels=labor_groups({b.pk:b for b in Brigade.objects.filter(company=version.company).select_related('group')},version.company)
        machine_labels=equipment_groups({e.pk:e for e in EquipmentType.objects.filter(company=version.company).select_related('category','parent__category')},version.company)
    for assignment in assignments:
        for token,(kind,label,rows) in expand(assignment).items():
            field='planned_liters' if kind=='fuel' else 'planned_count';values=[]
            for month in months:
                value=sum((Decimal(str(r.get(field,0))) for r in rows if r['date'].startswith(month.strftime('%Y-%m'))),ZERO)
                if kind!='fuel':value=value/Decimal(monthrange(month.year,month.month)[1])
                values.append({'month':month,'value':value,'editable':False})
            section=next(s for s in sections if s['kind']==kind)
            first=next(iter(rows),{})
            label_group=labor_labels.get(first.get('brigade_id'),'Без группы') if kind=='labor' else machine_labels.get(first.get('equipment_type_id'),('Без группы','none'))[0] if kind=='equipment' else 'Связи работ и ресурсов'
            group=next((g for g in section['groups'] if g['label']==label_group),None)
            if not group:group={'label':label_group,'entries':[]};section['groups'].append(group)
            resource_level=kind in {'labor','equipment'}
            assignment_entry={'label':label,'assignment':True,'measures':[{
                'field':'liters' if kind=='fuel' else 'count',
                'caption':'Расход · л' if kind=='fuel' else 'Среднее количество',
                'cells':values,
                'total':rounded_period_average([value['value'] for value in values],len(values)) if resource_level else sum((value['value'] for value in values),ZERO),
                'total_mode':'average' if resource_level else 'sum',
            }]}
            resource_id=first.get('brigade_id') if kind=='labor' else first.get('equipment_type_id') if kind=='equipment' else None
            assignment_entry.update(catalogue(kind,resource_id));group['entries'].append(assignment_entry)
    from types import SimpleNamespace
    from .plan_workbench import attach_work_hierarchy
    for section in sections:
        if section['kind']=='work':
            adapted={'kind':'work','groups':[{'entries':[SimpleNamespace(**entry,pk=entry['source'],comparison=[{'item_id_value':m['item_id']} for m in entry['measures']]) for entry in group['entries']]} for group in section['groups']]}
            attach_work_hierarchy([adapted])
            section['hierarchy']=adapted.get('hierarchy',[])
            section['hierarchy_by_work']=adapted.get('hierarchy_by_work',[])
            for root in section['hierarchy_by_work']:
                for package in root['packages']:
                    for work in package['works']:
                        totals=[];caption=''
                        for index,month in enumerate(months):
                            value=ZERO
                            for obj in work['objects']:
                                for entry in obj['entries']:
                                    for measure in entry.measures:
                                        caption=caption or measure.get('caption','')
                                        cell=measure.get('cells',[{} for _ in months])[index]
                                        if cell.get('value') is not None:value+=Decimal(str(cell['value']))
                            totals.append({'month':month,'value':value})
                        _,separator,unit=caption.rpartition(' · ')
                        work['totals']=totals
                        work['period_total']=sum((row['value'] for row in totals),ZERO)
                        work['unit']=unit if separator else ''
        if section['kind'] in {'labor','equipment'}:
            order=labor_group_order if section['kind']=='labor' else equipment_group_order
            section['groups'].sort(key=lambda group:order(group['label']))
            for group in section['groups']:
                group['unit']='чел.' if section['kind']=='labor' else 'ед.'
                group['totals']=[{'month':month,'value':sum((Decimal(str(measure['cells'][index]['value'] or 0)) for entry in group['entries'] for measure in entry['measures'] if measure.get('field')=='count'),ZERO)} for index,month in enumerate(months)]
                group['period_total']=rounded_period_average([row['value'] for row in group['totals']],len(group['totals']))
            section['unit']='чел.' if section['kind']=='labor' else 'ед.'
            section['total_label']='Средняя численность' if section['kind']=='labor' else 'Среднее количество'
            section['totals']=[{'month':month,'value':sum((group['totals'][index]['value'] for group in section['groups']),ZERO)} for index,month in enumerate(months)]
            section['period_total']=rounded_period_average([row['value'] for row in section['totals']],len(section['totals']))
        section['count']=sum(len(group['entries']) for group in section['groups'])
    return {'months':months,'sections':sections,'can_work':can_work,'can_resource':can_resource,'finance_summary':total(finance.values())}


def form_data(row):
    from django.forms.models import model_to_dict
    cls=WorkAllocationForm if isinstance(row,WorkMonthAllocation) else ResourceAllocationForm
    values=model_to_dict(row,fields=cls._meta.fields)
    values={name:'' if value is None else json.dumps(value) if name=='selected_item_ids' else value for name,value in values.items()}
    return cls,values


@retry_sqlite_busy
@transaction.atomic
def remove_work(user,version,source_id,key):
    """Remove one work from every month of this GPR, not from the catalogue."""
    version=GlobalPlanVersion.objects.select_for_update().select_related('workspace').get(pk=version.pk,company=user.company)
    require_planning_object(user,version.construction_object_id)
    can_work,_=permissions(user,version)
    if not can_work:raise PermissionDenied('Нет прав на удаление работ из этого плана.')
    try:
        source=WorkMonthAllocation.objects.select_for_update().select_related('work').get(pk=source_id,version=version,company=version.company)
    except (WorkMonthAllocation.DoesNotExist,ValueError,TypeError):
        raise ValidationError('Состав плана изменился. Обновите таблицу.')
    if key!=identity(source):raise ValidationError('Строка изменилась. Обновите таблицу.')
    from .resource_targets import identities
    assignments=version.resource_assignments.select_related('work','work_item').prefetch_related('extra_targets')
    linked=any(work_id==source.work_id for assignment in assignments for work_id,item_id in identities(assignment))
    linked=linked or version.resource_allocations.filter(graph_links__work_id=source.work_id).exists()
    if linked:raise ValidationError('Сначала снимите связи этой работы с ресурсами в интерфейсе связей.')
    rows=version.work_allocations.select_for_update().filter(work_id=source.work_id)
    old_value={'work_id':source.work_id,'work':source.work.name,'months':[month.isoformat() for month in rows.order_by('month').values_list('month',flat=True)]}
    count=rows.count()
    rows.delete()
    version.snapshot={};version.save(update_fields=['snapshot'])
    from apps.audit.models import AuditLog
    AuditLog.objects.create(user=user,action='DELETE',entity_type='planning.gprwork',entity_id=f'{version.pk}:{source.work_id}',old_value=old_value,comment='Работа удалена из всех месяцев черновика ГПР; справочник работ не изменён')
    return {'count':count,'label':source.work.name}


@retry_sqlite_busy
@transaction.atomic
def remove_resource(user,version,source_id,key,crew_mode=None):
    """Remove one manual resource identity from every month of this GPR."""
    version=GlobalPlanVersion.objects.select_for_update().select_related('workspace').get(pk=version.pk,company=user.company)
    require_planning_object(user,version.construction_object_id)
    if version.status not in {'DRAFT','REJECTED'} or version.workspace.is_archived:
        raise PermissionDenied('Ресурсы изменяются только в активном черновике ГПР.')
    try:
        source=ResourceMonthAllocation.objects.select_for_update().select_related('brigade','equipment_type').get(
            pk=source_id,version=version,company=version.company,
        )
    except (ResourceMonthAllocation.DoesNotExist,ValueError,TypeError):
        raise ValidationError('Строка ресурса изменилась. Обновите таблицу.')
    if key!=identity(source):raise ValidationError('Строка ресурса изменилась. Обновите таблицу.')
    from .formation_access import can_edit_resource
    if not can_edit_resource(user,version,source.kind,source.brigade,'delete'):
        raise PermissionDenied('Удаление этой строки не разрешено матрицей формирования плана.')
    fields={name:getattr(source,name) for name in (
        'kind','brigade_id','equipment_type_id','equipment_number','fuel_type','equipment_ref',
    )}
    targets=list(version.resource_allocations.select_for_update().select_related('brigade','equipment_type').filter(**fields).order_by('month','pk'))
    if not targets:raise ValidationError('Строка ресурса уже удалена. Обновите таблицу.')
    from .table_resource_crew import sync_monthly,MonthlyCrews
    crews = MonthlyCrews(user.company)
    from .crew_removal import monthly as remove_crew
    affected=[]
    for target in targets:
        month=target.month
        if target.kind=='labor':
            rows=list(version.resource_allocations.select_for_update().filter(month=month).select_related('brigade','equipment_type'))
            machines=[row for row in rows if row.kind=='equipment' and any(
                member['brigade_id']==target.brigade_id for member in crews.members(row.equipment_type,row.crew_data)
            )]
            if machines:
                if crew_mode not in {'detach','remove_equipment'}:
                    raise ValidationError('Должность входит в экипаж техники. Выберите, оставить технику или удалить её вместе с должностью.')
                actions={str(target.brigade_id):{'mode':crew_mode,'equipment':{str(machine.pk):'' for machine in machines}}}
                remove_crew(user,rows,{target.brigade_id},actions,crews=crews)
        target.delete();affected.append(month)
        if target.kind in {'labor','equipment'}:sync_monthly(user,version,month,crews=crews)
    version.snapshot={};version.save(update_fields=['snapshot'])
    from apps.audit.models import AuditLog
    AuditLog.objects.create(user=user,action='DELETE',entity_type='planning.gprresource',entity_id=f'{version.pk}:{key}',
        old_value={'kind':source.kind,'label':str(source.brigade or source.equipment_type or source.get_fuel_type_display()),'months':[str(month) for month in affected]},
        comment='Ресурс удалён из ГПР за весь период')
    return {'count':len(targets),'label':str(source.brigade or source.equipment_type or source.get_fuel_type_display())}


@retry_sqlite_busy
@transaction.atomic
def save(user,version,changes):
    version=GlobalPlanVersion.objects.select_for_update().select_related('workspace').get(pk=version.pk,company=user.company)
    require_planning_object(user,version.construction_object_id)
    can_work,can_resource=permissions(user,version)
    if not can_work and not can_resource:raise PermissionDenied('План недоступен для изменения.')
    if not isinstance(changes,list) or len(changes)>20000:raise ValidationError('Неверный размер изменений.')
    months={m.isoformat():m for m in editable_months(version)};pending={}
    for patch in changes:
        if not isinstance(patch,dict) or patch.get('kind') not in {'work','resource'} or patch.get('month') not in months:raise ValidationError('Недоступный месяц или строка.')
        iswork=patch['kind']=='work'
        if not (can_work if iswork else can_resource):raise PermissionDenied('Нет прав на этот раздел плана.')
        model=WorkMonthAllocation if iswork else ResourceMonthAllocation
        try:source=model.objects.select_related('work').get(pk=patch.get('source'),version=version,company=version.company) if iswork else model.objects.get(pk=patch.get('source'),version=version,company=version.company)
        except (model.DoesNotExist,ValueError,TypeError):raise ValidationError('Состав плана изменился. Обновите таблицу.')
        if not iswork:
            from .formation_access import require_month_row
            require_month_row(user,version,source)
        if patch.get('key')!=identity(source):raise ValidationError('Строка изменилась. Обновите таблицу.')
        key=(patch['kind'],patch['key'],patch['month'])
        if key not in pending:
            lookup={'work_id':source.work_id} if iswork else {name:getattr(source,name) for name in ['kind','brigade_id','equipment_type_id','equipment_number','fuel_type','equipment_ref']}
            row=model.objects.select_for_update().filter(version=version,company=version.company,month=months[patch['month']],**lookup).first()
            if str(patch.get('id') or '')!=str(row.pk if row else '') or patch.get('revision')!=(row.updated_at.isoformat() if row else 'missing'):raise ValidationError('Данные изменены другим пользователем. Обновите таблицу перед сохранением.')
            if not row:
                row=model(company=version.company,version=version,month=months[patch['month']],**lookup)
                if iswork:
                    choices=list(version.work_allocations.filter(work_id=source.work_id).values_list('selected_item_ids',flat=True))
                    row.selected_item_ids=[] if any(not selection for selection in choices) else sorted({pk for selection in choices for pk in selection})
                else:
                    row.rate=source.rate;row.load_profile=source.load_profile
                    if source.kind=='equipment':row.crew_data=deepcopy(source.crew_data)
            cls,data=form_data(row);pending[key]={'row':row,'cls':cls,'data':data,'fields':set()}
        entry=pending[key];field=patch.get('field');row=entry['row'];value=patch.get('value')
        if not isinstance(value,(str,int,float)) or not str(value).strip():raise ValidationError('Введите число или 0. Пустое поле не сохраняется.')
        value=str(value).replace('\u00a0','').replace(' ','').replace(',','.')
        if not isinstance(field,str):raise ValidationError('Неверное поле ячейки.')
        if field in entry['fields']:raise ValidationError('Ячейка передана дважды.')
        entry['fields'].add(field)
        if iswork and field and field.startswith('item:') and row.work.kind=='COMPOSITE':
            values=entry.setdefault('items',item_values(row))
            if field[5:] not in values:raise ValidationError('Работа не входит в состав этого месяца.')
            values[field[5:]]=value;entry['data']['edited_item_quantities']=json.dumps(values,default=str)
        elif field in ({'quantity'} if iswork and row.work.kind!='COMPOSITE' else {'liters','balance'} if not iswork and row.kind=='fuel' else {'count'} if not iswork else set()):entry['data'][field]=value
        else:raise ValidationError('Это поле нельзя менять в таблице.')
    forms=[]
    for entry in pending.values():
        form=entry['cls'](entry['data'],instance=entry['row'],version=version,month=entry['row'].month,user=user)
        if not form.is_valid():raise ValidationError([f'{entry["row"].month:%m.%Y}: '+str(error) for errors in form.errors.values() for error in errors])
        forms.append(form)
    crew_edits=defaultdict(dict)
    for form in forms:
        row=form.save()
        if isinstance(row,ResourceMonthAllocation) and row.kind=='labor' and 'count' in form.changed_data:crew_edits[row.month][row.pk]=form.cleaned_data['count']
    from .table_resource_crew import sync_monthly,MonthlyCrews
    crews = MonthlyCrews(user.company)
    warnings=[]
    for month in {form.instance.month for form in forms if isinstance(form.instance,ResourceMonthAllocation)}:sync_monthly(user,version,month,crews=crews,edited_counts=crew_edits[month],warnings=warnings)
    if forms:version.snapshot={};version.save(update_fields=['snapshot'])
    if any(isinstance(form.instance,ResourceMonthAllocation) for form in forms):
        from .preparation import service_changed
        service_changed(user,version)
    # The browser keeps the matrix open after an automatic save. Return the
    # authoritative ids and timestamps (crew synchronization can touch a row
    # once more) so the next edit uses a fresh optimistic-lock revision.
    saved=[];sent=set()
    for (kind,key,month),entry in pending.items():
        if kind!='work':continue
        row=entry['row'];row.refresh_from_db(fields=['updated_at'])
        saved.append({'kind':kind,'key':key,'month':month,'id':row.pk,'revision':row.updated_at.isoformat()});sent.add((kind,key,month))
    # Equipment edits can recalculate crew positions. Include every resource
    # row from the affected months, not only the submitted cells.
    resource_months={entry['row'].month for (kind,_,_),entry in pending.items() if kind=='resource'}
    for row in ResourceMonthAllocation.objects.filter(version=version,month__in=resource_months):
        key=identity(row);token=('resource',key,row.month.isoformat())
        if token in sent:continue
        values={field:str(getattr(row,field) or 0) for field in ('count','liters','balance')}
        saved.append({'kind':'resource','key':key,'month':row.month.isoformat(),'id':row.pk,
            'revision':row.updated_at.isoformat(),'values':values});sent.add(token)
    return {'count':len(forms),'cells':saved,'warnings':warnings}
