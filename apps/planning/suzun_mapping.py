"""Read-only matching for the resource GPR. Rebuild choices on each POST."""
from collections import defaultdict
from copy import copy
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Prefetch

from apps.resources.models import Brigade, EquipmentType
from apps.works.models import ProjectWork, ProjectWorkItem
from apps.works.planning_access import planning_works, allowed_item_ids, validate_plan_addition
from apps.works.unit_aliases import aliases
from core.excel_mapping import matches_name, name_key
from .gpr_excel import number
from .models import WorkMonthAllocation
from .suzun_excel import facility

KINDS = {'work': 'Работы', 'labor': 'Персонал', 'equipment': 'Техника'}


def catalogs(user, obj):
    units = aliases(user.company)

    def unit_key(value):
        value = value.rstrip(' .')
        return name_key(units.get(value, value)).replace('комлекс', 'комплекс')

    choices = defaultdict(dict)
    works = planning_works(ProjectWork.objects.filter(company=user.company,
        section__construction_object=obj, merged_source__isnull=True), user).select_related(
        'section', 'complex_object').prefetch_related(Prefetch('items',
        queryset=ProjectWorkItem.objects.filter(company=user.company)))
    for work in works:
        place = work.complex_object.name if work.complex_object_id else ''
        path = ' / '.join(filter(None, (place, work.section.name, work.name)))
        allowed = allowed_item_ids(work, user)
        if all(item.pk in allowed for item in work.items.all()):
            choices['work', unit_key(work.unit)][f'{path} · работа #{work.pk}'] = ('work', work, place)
        for item in work.items.all():
            if item.pk in allowed:
                label = f'{path} / {item.name} · подработа #{item.pk}'
                choices['work', unit_key(item.unit)][label] = ('item', item, place)
    for kind, model, field in [('labor', Brigade, 'group'), ('equipment', EquipmentType, 'category')]:
        for item in model.objects.filter(company=user.company, is_active=True,
                                         merge_source__isnull=True).select_related(field):
            group = getattr(getattr(item, field), 'name', '')
            label = f'{item.name} · {group} #{item.pk}'
            choices[kind, ''][label] = (kind, item, group)
    return choices, unit_key


def auto_choice(row, options):
    found = []
    for label, (_, item, place) in options.items():
        if row.get('facility') and name_key(facility(place)) != name_key(row['facility']):
            continue
        if matches_name(item, row['name']) or (row.get('original') and matches_name(item, row['original'])):
            found.append(label)
    if len(found) > 1 and row['kind'] != 'work':
        found = [label for label in found if name_key(options[label][2]) == name_key(row['section'])] or found
    return found


def review(user, obj, payload, data=None):
    choices, unit_key = catalogs(user, obj)
    # A facility row must resolve to an actual work package or item on a facility.
    for (kind, unit), options in list(choices.items()):
        if kind == 'work':
            choices['facility', unit] = {label: option for label, option in options.items() if option[2]}
    lists = {}
    lines = {}
    resolved = []
    seen = {}
    methods = {}
    for entry in payload['entries']:
        index, col, kind = entry['row'], entry['column'], entry['kind']
        key = ('facility' if entry.get('facility') else kind, unit_key(entry['unit']) if kind == 'work' else '')
        options = choices[key]
        if index not in lines:
            matches = auto_choice(entry, options)
            suggested = matches[0] if len(matches) == 1 else ''
            selected = data.get(f'map_{index}', '') if data is not None else suggested
            skip = data is not None and data.get(f'skip_{index}') == 'on'
            list_id = lists.setdefault(key, f'catalog-{len(lists)}')
            line = lines[index] = dict(entry, selected=selected, skip=skip, catalog=list_id,
                                      values=[], errors=[], suggested=suggested, label=KINDS[kind])
            if not skip and selected not in options:
                line['errors'].append('Несколько вариантов' if not selected and len(matches) > 1
                                      else 'Выберите соответствие из списка')
        line = lines[index]
        field = f'amount_{index}_{col}'
        raw = data.get(field, entry['quantity']) if data is not None else entry['quantity']
        line['values'].append(dict(field=field, month=entry['month'], raw=raw,
                                   original=entry['quantity'], note=entry['note']))
        if line['skip']:
            continue
        try:
            quantity = number(raw, count=kind != 'work')
            if quantity is None or quantity != quantity.quantize(Decimal('.001')):
                raise ValidationError('Укажите число с точностью до 0,001.')
        except ValidationError as exc:
            line['errors'].append(f"{entry['month'][:7]} · {exc.messages[0]}")
            continue
        if not quantity or line['selected'] not in options:
            continue
        target_type, target, _ = options[line['selected']]
        identity = target_type, target.pk, col
        if identity in seen:
            line['errors'].append(f"Совпадение со строкой {seen[identity]} за {entry['month'][:7]}")
        seen[identity] = index
        if kind == 'work':
            work_id = target.project_work_id if target_type == 'item' else target.pk
            if methods.setdefault((work_id, col), target_type) != target_type:
                line['errors'].append('В одном месяце выбраны комплекс целиком и его подработы.')
        resolved.append(dict(entry, target_type=target_type, target_id=target.pk, quantity=str(quantity)))
    first = next((line for line in lines.values() if line['errors']), None)
    if first:
        first['first_issue'] = True
    issues = sum(bool(line['errors']) for line in lines.values())
    return dict(lines=lines.values(), lists=[(code, choices[key].keys()) for key, code in lists.items()],
                issues=issues, resolved=resolved)


def save_works(user, obj, version, rows):
    packages = defaultdict(dict)
    for row in rows:
        if row['kind'] != 'work':
            continue
        month = date.fromisoformat(row['month'])
        if row['target_type'] == 'item':
            item = ProjectWorkItem.objects.select_for_update().get(pk=row['target_id'], company=user.company,
                project_work__section__construction_object=obj, is_archived=False)
            packages[item.project_work_id, month][str(item.pk)] = row['quantity']
        else:
            packages[row['target_id'], month][None] = row['quantity']
    for (pk, month), values in packages.items():
        work = ProjectWork.objects.select_for_update().get(pk=pk, company=user.company,
            section__construction_object=obj, is_archived=False, merged_source__isnull=True)
        old = version.work_allocations.select_for_update().filter(work=work, month=month).first()
        allocation = copy(old) if old else WorkMonthAllocation(company=user.company, version=version, work=work, month=month)
        if None in values:
            if allocation.item_quantities:
                raise ValidationError(f'«{work.name}» уже содержит объёмы подработ за {month:%m.%Y}.')
            allocation.quantity = Decimal(values[None])
        else:
            if old and old.quantity and not old.item_quantities:
                raise ValidationError(f'«{work.name}» уже содержит общий объём за {month:%m.%Y}.')
            allocation.item_quantities = {**allocation.item_quantities, **values}
            allocation.selected_item_ids = sorted(map(int, allocation.item_quantities))
        if old and old.selected_item_ids and None in values:
            raise ValidationError(f'«{work.name}» содержит выбранные подработы за {month:%m.%Y}.')
        validate_plan_addition(work, allocation.selected_item_ids, user, old)
        allocation.save()
