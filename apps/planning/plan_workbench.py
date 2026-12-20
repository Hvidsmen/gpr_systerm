"""A common presentation contract for monthly GPR and daily SMG editors.

GPR keeps its existing formset and complex-quantity engine as the write model.
The visible matrix binds to those fields; it does not introduce another store.
"""
import json
from collections import defaultdict
from copy import copy
from decimal import Decimal,InvalidOperation
from types import SimpleNamespace
from django.core.exceptions import ValidationError
from django.db import transaction
from core.permissions import PLAN_ROLES,require_roles,require_planning_object
from .models import DailyScheduleEntry,GlobalPlanVersion,ResourceMonthAllocation

ZERO=Decimal(0)
LABELS={'work':'Работы','labor':'Должности','equipment':'Техника','fuel':'ГСМ'}


def decimal(value):
    try:return Decimal(str(value or 0).replace(',','.'))
    except InvalidOperation:return ZERO


def month_resource_fields(data):
    """Return the persisted identity of a resource selected in an add form."""
    kind=data.get('kind')
    if kind not in {'labor','equipment','fuel'}:raise ValidationError('Выберите вид ресурса.')
    fields={'labor':{'brigade':data.get('brigade')},
        'equipment':{'equipment_type':data.get('equipment'),'equipment_number':''},
        'fuel':{'fuel_type':data.get('fuel'),'equipment_ref':''}}[kind]
    return kind,fields


def catalogue_options(works,choices,included=None):
    included=included or {}
    parents={w.pk:w for w in works.select_related('complex_object')}
    items={i.pk:(w,i) for w in works.prefetch_related('items') for i in w.items.all()}
    included_objects={parent.complex_object_id for work_id,parent in parents.items() if work_id in included and parent.complex_object_id}
    result=[]
    for _,group in choices:
        if not isinstance(group,(list,tuple)):continue
        for token,label in group:
            kind,pk=token.split(':');pk=int(pk)
            work=parents.get(pk) if kind=='package' else items.get(pk,(None,None))[0] if kind=='item' else None
            item=items.get(pk,(None,None))[1] if kind=='item' else None
            level='object' if kind=='object' else 'package' if kind=='package' and work.kind=='COMPOSITE' else 'work'
            if kind=='object':in_plan=pk in included_objects
            elif work and work.pk in included:
                selected=included[work.pk]
                in_plan=kind=='package' or selected is None or pk in selected
            else:in_plan=False
            result.append({'value':token,'label':label,'level':level,'object_id':str(pk) if kind=='object' else str(work.complex_object_id or '') if work else '',
                'package_id':str(work.pk) if work and work.kind=='COMPOSITE' else '',
                'name':item.name if item else work.name if work else label,'work_kind':work.kind if work else '',
                'parent_id':str(item.parent_id or '') if item else '','in_plan':in_plan})
    return result


def locate_work(entry,work,*,items=None,prices=None):
    """Present every historical plan/fact with current catalogue metadata."""
    metadata=entry.metadata
    if work:
        from apps.works.progress import work_specification
        live=work_specification(work,items=items,prices=prices)
        for field in ('name','unit','unit_price','kind','allow_fractional','items','complex_object_id','complex_object_name'):
            if field in live:metadata[field]=live[field]
        entry.label=work.name
    locate_hierarchy(entry,work)


def locate_hierarchy(entry,work):
    metadata=entry.metadata
    section_id=work.section_id if work else metadata.get('section_id')
    section_name=work.section.name if work else metadata.get('section_name') or 'Без раздела'
    object_id=work.complex_object_id if work else metadata.get('complex_object_id')
    object_name=work.complex_object.name if work and work.complex_object_id else metadata.get('complex_object_name') or 'Самостоятельные работы'
    entry.hierarchy_section_key='section:'+str(section_id or 'none')
    entry.hierarchy_section_name=section_name
    entry.hierarchy_object_key=entry.hierarchy_section_key+':object:'+str(object_id or 'none')
    entry.hierarchy_object_name=object_name
    entry.hierarchy_has_object=bool(object_id)
    entry.hierarchy_path=' → '.join([section_name,object_name,entry.label])


def _entry_value(entry,name,default=None):
    return entry.get(name,default) if isinstance(entry,dict) else getattr(entry,name,default)


def _visible_work_measures(entry):
    measures=_entry_value(entry,'measures') or _entry_value(entry,'comparison',[]) or []
    return [measure for measure in measures
        if measure.get('field','') not in {'ready','work_total'} and not measure.get('computed_source')]


def _measure_name_unit(measure):
    label=str(measure.get('caption') or measure.get('label') or '')
    name,separator,unit=label.rpartition(' · ')
    return (name,unit) if separator else (label,'')


def _same_label(left,right):
    return ' '.join(str(left or '').split()).casefold()==' '.join(str(right or '').split()).casefold()


def duplicate_package_label(package_name, package_unit, item_count, work_name, work_unit):
    """A filtered subset of a larger package must retain its parent level."""
    return item_count == 1 and _same_label(package_name, work_name) and _same_label(package_unit, work_unit)


def _redundant_single_work_package(entry,visible):
    """Whether a one-item package is only a duplicate presentation level."""
    metadata=_entry_value(entry,'metadata',{}) or {}
    if metadata.get('kind')!='COMPOSITE' or len(visible)!=1:return False
    item_count=metadata.get('catalog_item_count')
    if item_count is None:item_count=len(metadata.get('items',[]))
    work_name,work_unit=_measure_name_unit(visible[0])
    return duplicate_package_label(_entry_value(entry,'label'),metadata.get('unit'),item_count,work_name,work_unit)


def _hierarchy_fragment(entry,measure,display_label,*,show_actions,collapsed_package=False):
    fragment={**entry} if isinstance(entry,dict) else copy(entry)
    if isinstance(fragment,dict):
        if 'measures' in fragment:fragment['measures']=[measure]
        if 'comparison' in fragment:fragment['comparison']=[measure]
        fragment.update(display_label=display_label,fragment_mode=True,show_actions=show_actions,
            collapsed_package=collapsed_package)
    else:
        if hasattr(fragment,'measures'):fragment.measures=[measure]
        fragment.comparison=[measure];fragment.display_label=display_label
        fragment.fragment_mode=True;fragment.show_actions=show_actions
        fragment.collapsed_package=collapsed_package
    return fragment


def attach_work_hierarchy(sections):
    """Group by identity, never merge equally named objects from different sections."""
    for section in sections:
        if section['kind']!='work':continue
        roots={}
        for group in section['groups']:
            for entry in group['entries']:
                root=roots.setdefault(entry.hierarchy_section_key,{'key':entry.hierarchy_section_key,'label':entry.hierarchy_section_name,'objects':{}})
                obj=root['objects'].setdefault(entry.hierarchy_object_key,{'key':entry.hierarchy_object_key,'label':entry.hierarchy_object_name,'has_object':entry.hierarchy_has_object,'branches':[]})
                count=sum(bool(row.get('item_id_value')) for row in entry.comparison)
                visible=_visible_work_measures(entry);collapsed=_redundant_single_work_package(entry,visible)
                if collapsed:
                    work_label,_=_measure_name_unit(visible[0])
                    rows=[_hierarchy_fragment(entry,visible[0],work_label,show_actions=True,collapsed_package=True)]
                else:work_label=entry.label;rows=[entry]
                obj['branches'].append({'key':'work:'+str(entry.metadata.get('id') or entry.pk),'label':work_label,'entries':rows,
                    'is_package':entry.metadata.get('kind')=='COMPOSITE' and not collapsed,'count':count,'work_count':count or 1,
                    'collapsed_package':collapsed})
        tree=[]
        for root in roots.values():
            root['objects']=sorted(root['objects'].values(),key=lambda obj:(obj['label'].casefold(),obj['key']))
            for obj in root['objects']:
                obj['branches'].sort(key=lambda b:(b['label'].casefold(),b['key']))
                obj['count']=sum(b['work_count'] for b in obj['branches'])
            root['count']=sum(obj['count'] for obj in root['objects'])
            tree.append(root)
        section['hierarchy']=sorted(tree,key=lambda node:(node['label'].casefold(),node['key']))
        section['hierarchy_by_work']=work_first_hierarchy(section)


def work_first_hierarchy(section):
    """Build section → package → work → complex object with each control rendered once."""
    roots={}
    for group in section['groups']:
        for entry in group['entries']:
            metadata=entry.get('metadata',{}) if isinstance(entry,dict) else entry.metadata
            composite=metadata.get('kind')=='COMPOSITE'
            visible=_visible_work_measures(entry)
            if not visible:continue
            section_key=entry.get('hierarchy_section_key') if isinstance(entry,dict) else entry.hierarchy_section_key
            section_label=entry.get('hierarchy_section_name') if isinstance(entry,dict) else entry.hierarchy_section_name
            root=roots.setdefault(section_key,{'key':section_key,'label':section_label,'packages':{}})
            entry_label=entry.get('label') if isinstance(entry,dict) else entry.label
            collapsed=_redundant_single_work_package(entry,visible)
            package_key=('package:'+entry_label.casefold()) if composite and not collapsed else 'standalone'
            package=root['packages'].setdefault(package_key,{
                'key':section_key+':'+package_key,'label':entry_label if composite and not collapsed else 'Самостоятельные работы',
                'is_package':composite and not collapsed,'works':{},
            })
            object_key=entry.get('hierarchy_object_key') if isinstance(entry,dict) else entry.hierarchy_object_key
            object_label=entry.get('hierarchy_object_name') if isinstance(entry,dict) else entry.hierarchy_object_name
            has_object=entry.get('hierarchy_has_object') if isinstance(entry,dict) else entry.hierarchy_has_object
            for index,measure in enumerate(visible):
                item_id=measure.get('item_id') or measure.get('item_id_value')
                measure_label=measure.get('caption') or measure.get('label') or entry_label
                work_label=measure_label.rsplit(' · ',1)[0] if composite else entry_label
                work_key='work:'+measure_label.casefold() if composite else 'work:'+entry_label.casefold()
                work=package['works'].setdefault(work_key,{
                    'key':package['key']+':'+work_key,'label':work_label,'objects':[],
                })
                fragment=_hierarchy_fragment(entry,measure,object_label,show_actions=index==0,
                    collapsed_package=collapsed)
                work['objects'].append({
                    'key':work['key']+':'+object_key+':'+str(metadata.get('id') or index),
                    'label':object_label,'has_object':has_object,'entries':[fragment],
                })
    tree=[]
    for root in roots.values():
        packages=[]
        for package in root['packages'].values():
            works=[]
            for work in package['works'].values():
                work['objects'].sort(key=lambda node:(node['label'].casefold(),node['key']))
                work['count']=len(work['objects']);works.append(work)
            package['works']=sorted(works,key=lambda node:(node['label'].casefold(),node['key']))
            package['count']=sum(work['count'] for work in package['works']);packages.append(package)
        root['packages']=sorted(packages,key=lambda node:(not node['is_package'],node['label'].casefold(),node['key']))
        root['count']=sum(package['count'] for package in root['packages']);tree.append(root)
    return sorted(tree,key=lambda node:(node['label'].casefold(),node['key']))


def month_matrix(version,month,work_forms,resource_forms):
    grouped={kind:defaultdict(list) for kind in LABELS}
    from apps.resources.models import Brigade
    from .table_resource_crew import display_recipe
    from .resource_catalogue_links import catalogue_links
    catalogue=catalogue_links(version.company)
    from apps.resources.models import EquipmentType
    from .resource_group_totals import equipment_groups,labor_groups,group_label,attach_resource_totals
    equipment={e.pk:e for e in EquipmentType.objects.filter(company=version.company).select_related('category','parent__category').prefetch_related('crew_positions')}
    from apps.resources.models import PositionPlanningBrigade
    crew_mappings=dict(PositionPlanningBrigade.objects.filter(company=version.company,brigade__company=version.company).values_list('position_id','brigade_id'))
    equipment_categories=equipment_groups(equipment,version.company)
    brigades={b.pk:b for b in Brigade.objects.filter(company=version.company).select_related('group')}
    position_groups=labor_groups(brigades,version.company)
    def labor_group(brigade_id):
        return position_groups.get(brigade_id,'Без группы')
    def measure(label,value,field='',item=None,digits=6,norm=''):
        return {'label':label,'after':value,'before':ZERO,'delta':ZERO,'field':field,'item_id_value':item or '',
            'step':str(Decimal(1).scaleb(-digits)),'cells':[],'month_input':bool(field),'norm':norm}
    from .plan_finance import gpr_finances,total
    finance=gpr_finances(version,[form.instance for form in work_forms if form.instance.pk])
    for form in work_forms:
        row=form.instance
        if not row.work_id:continue
        work=row.work;items=list(work.items.all());selected=set(form['selected_item_ids'].value() or [])
        if isinstance(form['selected_item_ids'].value(),str):
            try:selected=set(json.loads(form['selected_item_ids'].value()) or [])
            except (ValueError,TypeError):selected=set(row.selected_item_ids)
        included=[i for i in items if not selected or i.pk in selected]
        values=row.item_quantities
        entered=form['edited_item_quantities'].value()
        if entered:
            try:
                parsed=json.loads(entered) if isinstance(entered,str) else entered
                if isinstance(parsed,dict) and parsed:values=parsed
            except (ValueError,TypeError):pass
        quantity=form['quantity'].value()
        entry=SimpleNamespace(pk='work:'+form.prefix,label=work.name,kind='work',native_prefix=form.prefix,work_id=work.pk,
            path=(work.complex_object.name+' → ' if work.complex_object_id else '')+work.name,
            metadata={'id':work.pk,'kind':work.kind,'unit':work.unit,'catalog_item_count':len(items)},reference='',can_edit=True,
            can_delete='DELETE' in form.fields and not form.fields['DELETE'].disabled,comparison=[],
            errors=[str(error) for errors in form.errors.values() for error in errors],profile=True,incomplete=work.kind=='COMPOSITE' and len(included)<len(items))
        if work.kind=='COMPOSITE':
            entry.comparison.append(measure('Готовые комплексы · '+work.unit,quantity))
            entry.comparison[0]['computed_source']=form.add_prefix('quantity')
            for item in included:
                value=values.get(str(item.pk),'0') if values else decimal(quantity)*item.quantity_per_unit
                entry.comparison.append(measure(item.name+' · '+item.unit,value,'quantity',item.pk,norm=item.quantity_per_unit))
        else:entry.comparison.append(measure('Объём · '+work.unit,quantity,'quantity',digits=3))
        entry.finance=finance.get(row.pk)
        locate_work(entry,work)
        group=work.complex_object.name if work.complex_object_id else 'Самостоятельные работы'
        grouped['work'][group].append(entry)
    for form in resource_forms:
        row=form.instance;kind=row.kind
        if kind not in LABELS or kind=='work':continue
        name=str(row.brigade if kind=='labor' else row.equipment_type if kind=='equipment' else row.get_fuel_type_display())
        entry=SimpleNamespace(pk='resource:'+form.prefix,label=name,kind=kind,native_prefix=form.prefix,path=name,metadata={},reference=row.equipment_number,can_edit=not any(f.disabled for f in form.fields.values()),
            can_delete='DELETE' in form.fields and not form.fields['DELETE'].disabled,
            comparison=[],errors=[str(error) for errors in form.errors.values() for error in errors])
        fields=[('Средняя численность, чел.' if kind=='labor' else 'Среднее количество, ед.','count',0)] if kind!='fuel' else [('Расход, л','liters',2),('Остаток, л','balance',2)]
        for label,field,digits in fields:entry.comparison.append(measure(label,form[field].value(),field,digits=digits))
        entry.resource_id=row.pk
        entry.brigade_id=row.brigade_id or ''
        vars(entry).update(catalogue(kind,row.brigade_id if kind=='labor' else row.equipment_type_id))
        entry.crew_recipe_json=json.dumps([{**m,'count':m['count']*int(row.crew_data.get('shifts_per_day',1))} for m in display_recipe(version.company,equipment[row.equipment_type_id],row.crew_data,mappings=crew_mappings)]) if kind=='equipment' else '[]'
        if kind=='equipment':entry.crew_note='Смен в день: '+str(row.crew_data.get('shifts_per_day',1))
        entry.crew_counts_json=json.dumps({'month':row.crew_data.get('count',0)}) if kind=='labor' else '{}'
        entry.crew_note='Численность включает экипаж техники. Можно добавить людей сверх экипажа.' if kind=='labor' and row.crew_data.get('count') else getattr(entry,'crew_note','')
        grouped[kind][labor_group(row.brigade_id) if kind=='labor' else equipment_categories.get(row.equipment_type_id,('Без категории','none')) if kind=='equipment' else 'Общие ресурсы объекта'].append(entry)
    # Captured assignments are shown once in the same summary as manual inputs.
    # Their dates, crew and quantities keep being edited by the existing service.
    from .work_resources import owner_rows,expand
    from calendar import monthrange
    days=Decimal(monthrange(month.year,month.month)[1])
    prefix=month.strftime('%Y-%m')
    for assignment in owner_rows(version):
        for key,(kind,label,rows) in expand(assignment).items():
            rows=[r for r in rows if r['date'].startswith(prefix)]
            if not rows:continue
            fields=[('Среднее количество · '+('чел.' if kind=='labor' else 'ед.'),'planned_count',0)] if kind!='fuel' else [('Расход · л','planned_liters',2)]
            comparisons=[]
            for title,field,_ in fields:
                value=sum((decimal(r.get(field)) for r in rows),ZERO)
                if field=='planned_count':value/=days
                comparisons.append(measure(title,value))
            grouped[kind][labor_group(rows[0].get('brigade_id')) if kind=='labor' else equipment_categories.get(rows[0].get('equipment_type_id'),('Без категории','none')) if kind=='equipment' else 'Назначения ресурсов'].append(SimpleNamespace(**catalogue(kind,rows[0].get('brigade_id') if kind=='labor' else rows[0].get('equipment_type_id')),pk='assignment:'+key,label=label,kind=kind,path=label,native_prefix='',can_edit=False,
                metadata={'resource_assignment_id':assignment.pk,'target_label':rows[0].get('target_label','')},reference='',comparison=comparisons,errors=[],assignment_id=assignment.pk))
    sections=[{'kind':kind,'label':LABELS[kind],'groups':[{'label':group_label(name),'entries':entries} for name,entries in sorted(groups.items())],
        'totals':[],'count':sum(len(entries) for entries in groups.values())} for kind,groups in grouped.items()]

    attach_resource_totals(sections,version.company)
    attach_work_hierarchy(sections)
    return {'sections':sections,'days':[],'finance_summary':total(finance.values())}


@transaction.atomic
def add_month_resource(user,version,month,data,*,crews=None):
    from .preparation import require_resource_input
    version=GlobalPlanVersion.objects.select_for_update().get(pk=version.pk,company=user.company)
    from .formation_access import can_edit_resource
    kind,fields=month_resource_fields(data);brigade=data.get('brigade')
    if not can_edit_resource(user,version,kind,brigade,'add'):raise PermissionDenied('Добавление этого ресурса не разрешено матрицей формирования плана.')
    require_planning_object(user,version.construction_object_id)
    from .bulk_add import editable_months
    if month not in editable_months(version):raise ValidationError('Месяц недоступен для редактирования.')
    from .table_resource_crew import shifts
    crew_data={'members':[]} if kind=='equipment' and not data.get('add_crew',True) else {}
    if kind=='equipment' and shifts(data.get('shifts_per_day',1))!=1:
        crew_data['shifts_per_day']=shifts(data['shifts_per_day'])
    row,created=ResourceMonthAllocation.objects.get_or_create(company=user.company,version=version,month=month,kind=kind,defaults={'rate':data.get('rate') or 0, 'crew_data':crew_data},**fields)
    if created:
        version.snapshot={};version.save(update_fields=['snapshot'])
        from apps.audit.models import AuditLog
        AuditLog.objects.create(user=user,action='CREATE',entity_type='planning.resourcemonthallocation',entity_id=str(row.pk),new_value={'kind':kind,'month':month.isoformat()},comment='Добавлена строка ресурса через общий интерфейс планирования')
    if kind=='equipment':
        from .table_resource_crew import add_monthly_crew
        created=bool(add_monthly_crew(user,version,month,data['equipment'],crews=crews)) or created
    if created:
        from .preparation import service_changed
        service_changed(user,version)
    return created


@transaction.atomic
def remove_smg_entry(user,schedule,entry_id,revision,*,removal_actions=None):
    from .daily_schedule_table import locked
    from .preparation import require_resource_input
    schedule=locked(user,schedule)
    entry=DailyScheduleEntry.objects.select_for_update().get(pk=entry_id,schedule=schedule)
    if entry.kind=='work':require_roles(user,PLAN_ROLES)
    else:
        from .formation_access import require_entry
        require_entry(user,entry,'delete')
    if entry.revision!=revision:raise ValidationError('Строка уже изменена. Обновите страницу.')
    if schedule.locked_before:raise ValidationError('Строка содержит сохранённые закрытые дни. Удаление недоступно.')
    if entry.metadata.get('resource_assignment_id'):raise ValidationError('Измените назначение в интерфейсе связей.')
    if entry.kind=='work':
        from .resource_targets import identities
        work=entry.metadata.get('id')
        if any(w==work for a in schedule.resource_assignments.all() for w,i in identities(a)) or schedule.entries.filter(graph_links__work_id=work).exists():
            raise ValidationError('Сначала снимите связи этой работы с ресурсами в интерфейсе связей.')
    if entry.kind=='labor':
        from .crew_removal import daily
        first=next(iter(entry.rows or entry.original),{})
        daily(user,schedule,first.get('brigade_id'),removal_actions)
    from apps.audit.models import AuditLog
    AuditLog.objects.create(user=user,action='DELETE',entity_type='planning.dailyscheduleentry',entity_id=str(entry.pk),old_value={'label':entry.label,'kind':entry.kind},comment='Удалена строка черновика СМГ')
    equipment=entry.kind in {'equipment','labor'}
    entry.delete()
    if equipment:
        from .table_resource_crew import sync_daily
        sync_daily(user,schedule)
    if entry.kind!='work':
        from .preparation import service_changed
        service_changed(user,schedule)
