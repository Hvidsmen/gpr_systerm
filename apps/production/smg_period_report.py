"""Read-only comparison against each site's applied monthly SMG, without GPR fallback."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.http import Http404
from apps.planning.daily_schedule import bounds
from apps.planning.models import DailySchedule, DailyScheduleEntry
from apps.resources.models import Brigade, EquipmentType, PositionPlanningBrigade
from apps.resources.brigade_merge import brigade_aliases
from apps.resources.equipment_merge import equipment_aliases
from apps.works.models import ProjectWork
from apps.personnel.models import Camp
from .models import DailyFact, EmployeeActivity, EquipmentActivity, LaborFact, EquipmentFact
from .transport_models import EquipmentDayRecord
from .camp_fuel_models import CampFuelDay,ENTRY_FUEL_CHOICES,FUEL_CHOICES
from .report_grouping import resource_groups, work_groups, daily_rows, selected_daily_totals, totals
from apps.resources.group_order import NONE, labor_group_order, equipment_group_order, position_group


def number(value):
    if value is None or value == '':
        return None
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def identity(value):
    try:
        return int(value) if value is not None and value != '' else None
    except (ValueError, TypeError):
        return None


def canonical(value, aliases):
    value = identity(value)
    seen = set()
    while value in aliases and value not in seen:
        seen.add(value)
        value = aliases[value]
    return value


def bucket(rows, key, label, unit, context=''):
    return rows.setdefault(key, dict(label=str(label), unit=str(unit), context=str(context),
        plan=None, actual=None, days=set(), daily={}, comments=[], operational_facts=[]))


def add(row, field, value, day=None):
    value = number(value)
    if value is not None:
        row[field] = (row[field] or Decimal(0)) + value
        if day:
            daily = row['daily'].setdefault(day.isoformat(), {'plan':None,'actual':None,'unit':row['unit']})
            daily[field] = (daily[field] or Decimal(0)) + value
        if field == 'actual' and day:
            row['days'].add(day)


def finish(rows):
    result = []
    for row in rows.values():
        plan, actual = row['plan'], row['actual']
        row['deviation'] = actual - plan if actual is not None and plan is not None else None
        row['percent'] = actual / plan * 100 if actual is not None and plan is not None and plan > 0 else None
        row['recorded_days'] = len(row.pop('days'))
        result.append(row)
    return sorted(result, key=lambda r: (r['context'].casefold(), r['label'].casefold(), r['unit']))


def sum_present(rows, field):
    values = [row[field] for row in rows if row.get(field) is not None]
    return sum(values, Decimal(0)) if values else None


def add_identified(rows, seen, site_id, day, key, identities):
    """Include a known person or machine once per day and catalogue position."""
    known = seen[day, key]
    add(rows[site_id, key], 'actual', len(identities - known), day)
    known.update(identities)


def resource_lines(rows, applied, dates, day):
    """Resolve local plan/fact coverage before grouping by canonical resource."""
    by_resource = defaultdict(list)
    for (site_id, key), row in rows.items():
        row.update(site_id=site_id, has_schedule=site_id in applied, recorded_days=len(row.pop('days')))
        by_resource[key].append(row)
    result = []
    for members in by_resource.values():
        row = members[0]
        if len(members) == 1:
            daily_rows(row, dates)
        else:
            row = {**row, **totals(members, dates)}
            row.pop('site_id')
            row['has_schedule'] = any(member['has_schedule'] for member in members)
            row['recorded_days'] = sum(cell['actual'] is not None for cell in row['daily'].values())
            row['row_count'] = row['daily'].get(day.isoformat(), {}).get('row_count', len(members))
        result.append(row)
    return sorted(result, key=lambda row: row['label'].casefold())


def resource_total(rows, dates, day, identified, aggregate):
    """Count a person/machine once per day even across different positions."""
    total = totals(rows, dates)
    for actual_day, ids in identified.items():
        values = total['daily'][actual_day.isoformat()]
        actual = Decimal(len(ids) + aggregate[actual_day])
        values['actual'] = actual
        if values['deviation'] is not None:
            values['deviation'] = actual - values['plan']
        if values['percent'] is not None:
            values['percent'] = actual / values['plan'] * 100
    return selected_daily_totals(total, day)


def build(obj, day, schedule_id=None, *, day_only=False, equipment_only=False, include_fuel=True,
          sites=None, work_layout='work'):
    start, end = bounds(day.replace(day=1))
    # The selector supplies only accessible sites. Pinned revisions always belong
    # to the selected object alone, even if it is the parent of other SMGs.
    by_id = {obj.pk: obj}
    if sites is not None and not schedule_id:
        by_id.update((site.pk, site) for site in sites
                     if site.company_id == obj.company_id and site.project_id == obj.project_id)
    multiple = len(by_id) > 1
    schedules = DailySchedule.objects.filter(company=obj.company, construction_object_id__in=by_id, month=start)
    if day_only:
        start = end = day
    labor_unit = 'чел.'
    equipment_unit = 'ед.'
    applied = {}
    if schedule_id:
        schedule = schedules.filter(pk=identity(schedule_id), status__in=['APPLIED', 'ARCHIVED']).first()
        if schedule is None:
            raise Http404('Эта версия СМГ недоступна для выбранного объекта и месяца.')
        applied[obj.pk] = schedule
    else:
        for current in schedules.filter(status='APPLIED').order_by('-revision', '-pk'):
            applied.setdefault(current.construction_object_id, current)
    site_schedules = [(site, applied.get(site.pk)) for site in by_id.values()]

    def site_caption(site_id, label):
        return f'{by_id[site_id].name} · {label}' if multiple else label

    # Work IDs are local to each site, including SMGs inherited by subobjects.
    works = {} if equipment_only else {w.pk: w for w in ProjectWork.objects.filter(company=obj.company,
        section__construction_object_id__in=by_id).select_related('section', 'complex_object').prefetch_related('items')}
    work_rows, labor_rows, equipment_rows, fuel_rows = {}, {}, {}, {}
    operational_matches=[]
    labor_alias = {} if equipment_only else brigade_aliases(obj.company)
    equipment_alias = equipment_aliases(obj.company)
    brigade_models = {} if equipment_only else {b.pk: b for b in Brigade.objects.filter(company=obj.company).select_related('group')}
    brigades = {pk:b.name for pk,b in brigade_models.items()}
    types = {t.pk: t for t in EquipmentType.objects.filter(company=obj.company).select_related('category')}

    def equipment_key(pk):
        pk = canonical(pk, equipment_alias)
        item = types.get(pk)
        return canonical(item.parent_id, equipment_alias) if item and item.parent_id else pk

    def resource(rows, site_id, pk, label, unit):
        target = bucket(rows, (site_id, pk), label, unit)
        item = brigade_models.get(pk) if rows is labor_rows else types.get(pk) if rows is equipment_rows else None
        group = (item.group if item and item.group_id else None) if rows is labor_rows else (item.category if item and item.category_id else None) if rows is equipment_rows else None
        if group and group.company_id != obj.company_id:group = None
        rank = labor_group_order(group) if rows is labor_rows else equipment_group_order(group)
        target.update(group=group.name if group else 'Без группы',group_id=group.pk if group else None,group_order=rank[0])
        return target

    def work_row(site_id, work_id, item_id):
        work = works.get(work_id)
        if not work or work.section.construction_object_id != site_id:
            return None
        # A composite's header is not an additional completed work quantity.
        if work.kind == 'COMPOSITE' and item_id is None:
            return None
        item = next((i for i in work.items.all() if i.pk == item_id and i.company_id == obj.company_id), None) if item_id else None
        if item_id and item is None:
            return None
        label = item.name if item else work.name
        unit = item.unit if item else work.unit
        section = work.section.name
        context = ' → '.join(p for p in [section,
            work.complex_object.name if work.complex_object_id else '', work.name if item else ''] if p)
        target = bucket(work_rows, (work_id, item_id, unit), label, unit, context)
        target.update(site_id=site_id, has_schedule=site_id in applied,
            section_id=work.section_id,section=section,kind=work.kind,
            complex_id=work.complex_object_id,complex=work.complex_object.name if work.complex_object_id else '',
            package=work.name if item else '')
        return target

    def operational_row(site_id, fact):
        match=getattr(fact,'operational_match',None)
        if match:
            return work_row(site_id, match.target_work_id,match.target_item_id)
        work = works.get(fact.project_work_id)
        if not work or not fact.operational_key:
            return None
        # Older/manual rows may have been saved before both fields became
        # mandatory.  They still carry a real daily quantity and must not
        # disappear from either report.
        label = fact.operational_name.strip() or 'Работа без названия'
        unit = fact.operational_unit.strip() or work.unit
        section = work.section.name
        context = ' → '.join(p for p in [section,
            work.complex_object.name if work.complex_object_id else '', work.name] if p)
        target = bucket(work_rows, ('operational', site_id, fact.operational_key, unit), label, unit, context)
        target.update(site_id=site_id, has_schedule=site_id in applied,
            section_id=work.section_id, section=section, kind='OPERATIONAL',
            complex_id=work.complex_object_id, complex=work.complex_object.name if work.complex_object_id else '',
            package=work.name)
        return target

    schedule_sites = {current.pk: site_id for site_id, current in applied.items()}
    entries = DailyScheduleEntry.objects.filter(schedule_id__in=schedule_sites).order_by('pk')
    if equipment_only:
        entries = entries.filter(kind='equipment')
    for entry in entries:
        site_id = schedule_sites[entry.schedule_id]
        if entry.kind=='fuel' and not include_fuel:continue
        metadata = entry.metadata or {}
        work_id = identity(metadata.get('id'))
        if entry.kind == 'work' and work_id is None and entry.key.startswith('work:'):
            work_id = identity(entry.key.split(':')[1])
        for value in entry.rows:
            try:
                row_day = date.fromisoformat(value.get('date', ''))
            except (ValueError, TypeError):
                continue
            if not start <= row_day <= end:
                continue
            if entry.kind == 'work':
                target = work_row(site_id, work_id, identity(value.get('item_id')))
                if target is not None:
                    add(target, 'plan', value.get('quantity'), row_day)
            elif entry.kind == 'labor':
                pk = canonical(value.get('brigade_id'), labor_alias)
                if pk in brigades:
                    target = resource(labor_rows, site_id, pk, brigades[pk], labor_unit)
                    add(target, 'plan', value.get('planned_workers', value.get('planned_count')), row_day)
            elif entry.kind == 'equipment':
                pk = equipment_key(value.get('equipment_type_id'))
                if pk in types:
                    target = resource(equipment_rows, site_id, pk, types[pk].name, equipment_unit)
                    add(target, 'plan', value.get('planned_count'), row_day)
            elif entry.kind == 'fuel':
                # Planning still stores/labels liters. Warehouse numbers are m³;
                # scopes and units intentionally remain separate, never silently converted.
                pk = value.get('fuel_type') or 'DIESEL'
                from .models import FuelFact
                label = dict(FuelFact.FUEL_TYPE_CHOICES).get(pk, entry.label or str(pk))
                add(resource(fuel_rows, site_id, pk, site_caption(site_id, label), 'л'), 'plan', value.get('planned_liters'), row_day)

    scope = dict(company=obj.company, construction_object_id__in=by_id, date__range=(start, end))
    named_labor = defaultdict(set)
    all_labor = defaultdict(set)
    extra_labor = defaultdict(int)
    if not equipment_only:
        for fact in DailyFact.objects.filter(company=obj.company, project_work__section__construction_object_id__in=by_id,
                date__range=(start, end)).select_related('operational_match__target_work','operational_match__target_item').order_by('pk'):
            if fact.project_work_id not in works:
                continue
            site_id = works[fact.project_work_id].section.construction_object_id
            target = operational_row(site_id, fact) if fact.operational_key else work_row(site_id, fact.project_work_id, fact.work_item_id)
            if target is not None:
                add(target, 'actual', fact.actual_quantity, fact.date)
                text=(fact.comment or '').strip()
                if text:
                    entry={'date':fact.date,'text':text}
                    if entry not in target['comments']:target['comments'].append(entry)
                if fact.operational_key:
                    match=getattr(fact,'operational_match',None)
                    matching={'id':fact.pk,'date':fact.date,'name':fact.operational_name or 'Работа без названия',
                        'unit':fact.operational_unit,'matched':bool(match),'target':match.target_label if match else ''}
                    target['operational_facts'].append(matching);operational_matches.append(matching)

        mapping = dict(PositionPlanningBrigade.objects.filter(company=obj.company).values_list('position_id', 'brigade_id'))
        activities = EmployeeActivity.objects.filter(**scope).select_related(
            'employee__position__planning_mapping__brigade__group', 'position__planning_mapping__brigade__group',
            'planning_position__planning_mapping__brigade__group')
        for activity in activities:
            site_id = activity.construction_object_id
            if activity.planning_position_id:
                position = activity.planning_position
                pk = canonical(mapping.get(position.pk), labor_alias)
                key = pk if pk in brigades else f'planning-position:{position.pk}'
                label = brigades.get(pk) or position.name
                resource(labor_rows, site_id, key, label, labor_unit)
            else:
                position = activity.position or activity.employee.position
                key = f'staff-position:{position.pk if position else "unknown"}'
                label = position.name if position else 'Должность не указана'
                target = bucket(labor_rows, (site_id, key), label, labor_unit)
                target.update(group='Люди без должностей СМГ', group_id='non-smg',
                    group_order=NONE, subgroup=position_group(position))
            named_labor[(site_id, activity.date, key)].add(activity.employee_id)
        named_days = set()
        people_by_position = defaultdict(set)
        for (site_id, actual_day, key), employees in named_labor.items():
            named_days.add((site_id, actual_day))
            all_labor[actual_day].update(employees)
            add_identified(labor_rows, people_by_position, site_id, actual_day, key, employees)
        for fact in LaborFact.objects.filter(**scope):
            site_id = fact.construction_object_id
            pk = canonical(fact.brigade_id, labor_alias)
            if (site_id, fact.date, pk) not in named_labor and pk in brigades:
                add(resource(labor_rows, site_id, pk, brigades[pk], labor_unit), 'actual', fact.actual_workers, fact.date)
                # The dispatcher projects named staff into LaborFact. Other sites
                # (notably contractors) can have only headcounts on the same day.
                if (site_id, fact.date) not in named_days:
                    extra_labor[fact.date] += fact.actual_workers or 0

    named_equipment = defaultdict(set)
    all_equipment = defaultdict(set)
    extra_equipment = defaultdict(int)
    projected_equipment_days = set()
    transport_days = set()
    for record in EquipmentDayRecord.objects.filter(**scope).select_related('equipment__type'):
        pk = equipment_key(record.planning_type_id or record.equipment.type_id)
        if pk not in types:
            continue
        site_id = record.construction_object_id
        transport_days.add((site_id, record.date, record.equipment_id))
        # The legacy transport projection may still carry the machine's model/root
        # instead of its explicit planning override. Suppress both projections.
        projected_equipment_days.add((site_id, record.date, equipment_key(record.equipment.type_id)))
        resource(equipment_rows, site_id, pk, types[pk].name, equipment_unit)
        machines = named_equipment[site_id, record.date, pk]  # An explicitly idle day is an actual zero.
        if record.status == 'WORKED':
            machines.add(record.equipment_id)
    for activity in EquipmentActivity.objects.filter(**scope).select_related('equipment__type'):
        site_id = activity.construction_object_id
        if (site_id, activity.date, activity.equipment_id) in transport_days:
            continue
        pk = equipment_key(activity.equipment.type_id)
        if pk not in types:
            continue
        resource(equipment_rows, site_id, pk, types[pk].name, equipment_unit)
        machines = named_equipment[site_id, activity.date, pk]
        if activity.state == 'WORKING':
            machines.add(activity.equipment_id)
    machines_by_type = defaultdict(set)
    for (site_id, actual_day, pk), machines in named_equipment.items():
        all_equipment[actual_day].update(machines)
        add_identified(equipment_rows, machines_by_type, site_id, actual_day, pk, machines)
    # Only suppress a projection for the same site, type and day.
    for fact in EquipmentFact.objects.filter(**scope):
        site_id = fact.construction_object_id
        pk = equipment_key(fact.equipment_type_id)
        key = site_id, fact.date, pk
        if key not in named_equipment and key not in projected_equipment_days and pk in types:
            target = resource(equipment_rows, site_id, pk, types[pk].name, equipment_unit)
            if fact.equipment_id and fact.actual_count == 1:
                add_identified(equipment_rows, machines_by_type, site_id, fact.date, pk, {fact.equipment_id})
                all_equipment[fact.date].add(fact.equipment_id)
            else:
                add(target, 'actual', fact.actual_count, fact.date)
                extra_equipment[fact.date] += fact.actual_count

    camps = [] if equipment_only or not include_fuel else list(Camp.objects.filter(company=obj.company, object_links__company=obj.company,
        object_links__construction_object_id__in=by_id).distinct().order_by('name', 'pk'))
    fuel_days = defaultdict(list)
    fuel_records=list(CampFuelDay.objects.none() if equipment_only or not include_fuel else CampFuelDay.objects.filter(company=obj.company, camp__in=camps,
            fuel_type__in=['TOTAL',*dict(ENTRY_FUEL_CHOICES)], date__range=(start, end)).order_by('date', 'pk'))
    detailed_days={(record.camp_id,record.date) for record in fuel_records if record.fuel_type!='TOTAL'}
    for record in fuel_records:
        if record.fuel_type=='TOTAL' and (record.camp_id,record.date) in detailed_days:continue
        fuel_days[(record.camp_id,record.fuel_type)].append(record)
    warehouse = []
    for camp in camps:
        present=[fuel_type for fuel_type in [*dict(ENTRY_FUEL_CHOICES),'TOTAL'] if (camp.pk,fuel_type) in fuel_days]
        for fuel_type in present or list(dict(ENTRY_FUEL_CHOICES)):
            records=fuel_days[(camp.pk,fuel_type)]
            label=dict(FUEL_CHOICES)[fuel_type] if fuel_type!='TOTAL' else 'Общий ГСМ · архив'
            warehouse.append(dict(label=f'{camp.name} · {label}',fuel_type=fuel_type,unit='м³', recorded_days=len(records),
                received=sum((r.received_liters for r in records), Decimal(0)) if records else None,
                actual=sum((r.actual_liters for r in records), Decimal(0)) if records else None))

    dates=[start+timedelta(days=i) for i in range((end-start).days+1)]
    works_finished = finish(work_rows)
    for row in works_finished:
        daily_rows(row, dates)
    object_first = work_layout == 'object'
    grouped_works = work_groups(works_finished, dates, combine_sections=multiple, object_first=object_first)
    labor_finished = resource_lines(labor_rows, applied, dates, day)
    equipment_finished = resource_lines(equipment_rows, applied, dates, day)
    fuel_finished = finish(fuel_rows)
    for row in equipment_finished:
        if row['plan'] is None and row['actual'] is not None:
            row['subgroup']=row.get('group') or 'Без группы'
            row.update(group='Техника вне СМГ',group_id='non-smg',group_order=NONE)
    for (site_id, _), row in fuel_rows.items():
        row.update(site_id=site_id, has_schedule=site_id in applied)
    for row in labor_finished+equipment_finished:selected_daily_totals(row,day)
    labor_total = resource_total(labor_finished, dates, day, all_labor, extra_labor)
    equipment_total = resource_total(equipment_finished, dates, day, all_equipment, extra_equipment)
    labor_grouped=resource_groups(labor_finished,dates)
    equipment_grouped=resource_groups(equipment_finished,dates)
    for group in labor_grouped+equipment_grouped:
        selected_daily_totals(group['total'],day)
        for subgroup in group.get('subgroups',[]):selected_daily_totals(subgroup['total'],day)
    return dict(work_groups=grouped_works,labor_groups=labor_grouped,equipment_groups=equipment_grouped,
        work_count=sum(len(section['works']) for section in grouped_works), object_first=object_first,
        object=obj, start=start, end=end, day=day, schedule=applied.get(obj.pk),site_schedules=site_schedules,
        equipment_only=equipment_only, day_only=day_only, include_fuel=include_fuel,
        period_days=(end-start).days+1, works=works_finished, labor=labor_finished,
        operational_matches=sorted(operational_matches,key=lambda fact:(fact['date'],fact['name'],fact['id'])),
        labor_total=labor_total,equipment=equipment_finished,equipment_total=equipment_total,
        fuel=fuel_finished, fuel_total={'plan':sum_present(fuel_finished,'plan')}, warehouse=warehouse,
        warehouse_total={'received':sum_present(warehouse,'received'),'actual':sum_present(warehouse,'actual')})
