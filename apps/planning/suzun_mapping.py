"""Read-only matching for the resource GPR. Rebuild choices on each POST."""
from collections import defaultdict
from copy import copy
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Prefetch

from apps.resources.equipment_levels import gpr_types
from apps.resources.models import Brigade, EquipmentType
from apps.works.models import ProjectWork, ProjectWorkItem
from apps.works.planning_access import planning_works, allowed_item_ids, validate_plan_addition
from apps.works.unit_aliases import aliases
from core.excel_mapping import matches_name, name_key
from .gpr_excel import number
from .models import WorkMonthAllocation
from .smg_mapping_memory import load_choices, source_key
from .suzun_excel import facility

KINDS = {'work': 'Работы', 'labor': 'Персонал', 'equipment': 'Техника для планирования'}


COUNT_UNITS = ('шт', 'компл', 'комплекс')


def resource_label(kind, item):
    group = item.group if kind == 'labor' else item.category
    marker = 'внешняя · ' if item.is_external else ''
    return f'{item.name} · {marker}{getattr(group, "name", "")} #{item.pk}'


def catalogs(user, obj, *, inherited=None):
    units = aliases(user.company)

    def unit_key(value):
        symbol = units.get(value, units.get(value.rstrip(' .'), value))
        key = name_key(symbol).replace('комлекс', 'комплекс')
        # Excel and the catalogue can use different alphabets for metres.
        compact = key.replace('.', '').replace(' ', '').replace('\u200b', '')
        if compact in {'m', 'м', 'мп', 'пм', 'погм', 'мпог', 'метр', 'метры', 'метров'}:
            return 'м'
        if key in {'компл', 'комплект', 'комплекта', 'комплектов', 'к-т'}:
            return 'компл'
        if key in {'штука', 'штуки', 'штук'}:
            return 'шт'
        return key

    choices = defaultdict(dict)
    inherited = inherited or {}
    works = planning_works(ProjectWork.objects.filter(company=user.company,
        section__construction_object=obj, merged_source__isnull=True), user).select_related(
        'section', 'complex_object').prefetch_related(Prefetch('items',
        queryset=ProjectWorkItem.objects.filter(company=user.company)))
    if inherited:
        works = works.exclude(pk__in=[pk for pk, items in inherited.items() if not items])
    for work in works:
        place = work.complex_object.name if work.complex_object_id else ''
        path = f'{place or work.section.name} / {work.name}'
        category = 'комплекс' if work.kind == 'COMPOSITE' else 'работа'
        allowed = allowed_item_ids(work, user)
        if work.pk in inherited:
            allowed &= inherited[work.pk]
        if all(item.pk in allowed for item in work.items.all()):
            choices['work', unit_key(work.unit)][f'{path} · {work.unit or "без ед."} · {category} #{work.pk}'] = ('work', work, place)
        for item in work.items.all():
            if item.pk in allowed:
                label = f'{path} / {item.name} · {item.unit} · подработа #{item.pk}'
                choices['work', unit_key(item.unit)][label] = ('item', item, place)
    for kind, model, field in [('labor', Brigade, 'group'), ('equipment', EquipmentType, 'category')]:
        resources = model.objects.filter(company=user.company, is_active=True, merge_source__isnull=True)
        if kind == 'equipment':
            resources = gpr_types(resources, obj)
        elif not obj.is_external:
            resources = resources.filter(is_external=False)
        for item in resources.select_related(field):
            group = getattr(getattr(item, field), 'name', '')
            label = resource_label(kind, item)
            choices[kind, ''][label] = (kind, item, group)
    return choices, unit_key


def auto_choice(row, options):
    found = []
    for label, (_, item, place) in options.items():
        if row.get('facility') and name_key(facility(place)) != name_key(row['facility']):
            continue
        if matches_name(item, row['name']) or (row.get('original') and matches_name(item, row['original'])):
            found.append(label)
    # A facility row identifies the individual work inside its matching package.
    if row.get('facility') and row['kind'] == 'work' and len(found) == 2:
        items = [label for label in found if options[label][0] == 'item']
        packages = [options[label][1] for label in found if options[label][0] == 'work']
        if items and packages and options[items[0]][1].project_work_id == packages[0].pk:
            return items
    if len(found) > 1 and row['kind'] != 'work':
        found = [label for label in found if name_key(options[label][2]) == name_key(row['section'])] or found
    return found


def review(user, obj, payload, data=None, *, inherited=None, replace_works=False):
    choices, unit_key = catalogs(user, obj, inherited=inherited)
    previous, shared = load_choices(user, obj) if payload.get('daily') else ({}, set())
    if payload.get('daily'):
        # Daily cells belong to individual work items, never to their subtotal.
        for key, options in choices.items():
            choices[key] = {k: v for k, v in options.items()
                            if v[0] != 'work' or v[1].kind != 'COMPOSITE'}
    precision = Decimal('.000001' if payload.get('daily') and not payload.get('facts') else '.001')
    # Send the full work directory once. Only compatible choices may be posted.
    directory = []
    has_facilities = False
    for (kind, unit), options in list(choices.items()):
        if kind == 'work':
            choices['facility', unit] = {label: option for label, option in options.items() if option[2]}
            has_facilities |= bool(choices['facility', unit])
            for label, (target_type, target, place) in options.items():
                directory.append(dict(label=label, unit=unit, place=facility(place),
                                      count_unit=unit in COUNT_UNITS, symbol=target.unit, item=target_type == 'item'))
    directory.sort(key=lambda option: option['label'].casefold())
    # Different count units require explicit approval, never automatic matching.
    manual_choices = {
        (scope, source): {label: option for unit in COUNT_UNITS if unit != source
                          for label, option in choices[scope, unit].items()}
        for scope in ('work', 'facility') for source in COUNT_UNITS
    }
    lists = {}
    lines = {}
    resolved = []
    seen_works = {}
    resources = {}
    methods = {}
    for entry in payload['entries']:
        period = entry['month'] if payload.get('daily') else entry['month'][:7]
        index, col, kind = entry['row'], entry['column'], entry['kind']
        key = ('facility' if entry.get('facility') else kind, unit_key(entry['unit']) if kind == 'work' else '')
        options = choices[key]
        manual = manual_choices.get(key, {})
        if index not in lines:
            source = source_key(entry, key[1]) if payload.get('daily') else None
            if source in previous:
                # Resolve IDs against today's permitted choices only. A stale
                # assignment must not silently switch to a similar name.
                matches = []
                suggested = next((label for group in (options, manual)
                                  for label, (model, item, _) in group.items()
                                  if previous[source] == [model, item.pk]), '')
            else:
                matches = auto_choice(entry, options)
                suggested = matches[0] if len(matches) == 1 else ''
            selected = data.get(f'map_{index}', '') if data is not None else suggested
            if payload.get('daily') and selected not in options and selected not in manual:
                # Never echo a stale or out-of-scope choice as a selected option.
                selected = ''
            if kind == 'equipment' and selected not in options:
                selected = ''
            skip = data is not None and data.get(f'skip_{index}') == 'on'
            list_id = 'work-directory' if kind == 'work' else lists.setdefault(key, f'catalog-{len(lists)}')
            line = lines[index] = dict(entry, selected=selected, skip=skip, catalog=list_id, unit_key=key[1],
                                      count_unit=key in manual_choices, values=[], errors=[], suggested=suggested, label=KINDS[kind])
            if payload.get('daily'):
                line['source_key'] = source
                line['remembered'] = source in previous and bool(suggested) and selected == suggested
                line['shared_choice'] = line['remembered'] and source in shared
            if selected in manual:
                line['target_unit'] = manual[selected][1].unit
                line['confirmed'] = data is not None and data.get(f'confirm_set_{index}') == selected
                if not skip and not line['confirmed']:
                    line['errors'].append(f'Подтвердите объёмы в «{line["target_unit"]}».')
            elif not skip and selected not in options:
                if source in previous and not suggested:
                    reason = ('Ранее выбраны разные позиции. Уточните соответствие.'
                              if previous[source] is None else 'Прошлый выбор недоступен. Выберите другую позицию.')
                elif not options and manual:
                    reason = 'Выберите работу и проверьте объёмы в единицах справочника.'
                elif not options and kind == 'work':
                    if not directory:
                        reason = 'В выбранном строительном объекте нет доступных работ.'
                    elif entry.get('facility') and not has_facilities:
                        reason = 'Нет работ, связанных с комплексными объектами. Проверьте раздел и привязку работ.'
                    else:
                        reason = f'Нет доступных работ с единицей «{entry["unit"]}». Проверьте единицы в справочнике.'
                elif not options:
                    reason = 'В справочнике нет доступных позиций.'
                elif not selected and len(matches) > 1:
                    reason = 'Несколько вариантов'
                else:
                    reason = 'Выберите соответствие из списка'
                line['errors'].append(reason)
            if payload.get('daily') and line['errors']:
                # The browser can recheck the choice and unit confirmation.
                # Keep quantity and duplicate errors until the next server check.
                line['selection_error'] = line['errors'][0]
        line = lines[index]
        field = f'amount_{index}_{col}'
        raw = data.get(field, entry['quantity']) if data is not None else entry['quantity']
        line['values'].append(dict(field=field, month=entry['month'], raw=raw,
                                   original=entry['quantity'], note=entry['note']))
        if line['skip']:
            if payload.get('facts') and kind == 'work' and line['selected']:
                target_type, target, _ = options.get(line['selected']) or manual[line['selected']]
                line['skipped_target'] = target_type, target.pk
            continue
        try:
            quantity = number(raw, count=kind != 'work')
            if quantity is None and replace_works and kind == 'work':
                # A cell cleared in the preview is a missing Excel value too.
                continue
            if quantity is None or quantity != quantity.quantize(precision):
                raise ValidationError(f'Укажите число с точностью до {precision}.')
        except ValidationError as exc:
            line['errors'].append(f"{period} · {exc.messages[0]}")
            continue
        if line.get('target_unit'):
            if not line['confirmed']:
                continue
            options = manual
        if (not quantity and not payload.get('daily')) or line['selected'] not in options:
            continue
        target_type, target, _ = options[line['selected']]
        if payload.get('daily'):
            line['matched_target'] = target_type, target.pk
        identity = target_type, target.pk, col
        if kind in ('equipment', 'labor') and identity in resources:
            resource = resources[identity]
            total = Decimal(resource['quantity']) + quantity
            try:
                number(total, count=True)
            except ValidationError:
                line['errors'].append(f"Сумма со строкой {resource['row']} превышает допустимую численность.")
            else:
                resource['quantity'] = str(total)
            continue
        if kind == 'work':
            if identity in seen_works:
                line['errors'].append(f"Совпадение со строкой {seen_works[identity]} за {period}")
            seen_works[identity] = index
            work_id = target.project_work_id if target_type == 'item' else target.pk
            if methods.setdefault((work_id, col), target_type) != target_type:
                line['errors'].append('В одном месяце выбраны комплекс целиком и его подработы.')
        result = dict(entry, target_type=target_type, target_id=target.pk, quantity=str(quantity))
        if kind == 'work':
            result.update(parent_id=work_id, target_unit_label=target.unit)
        if kind in ('equipment', 'labor'):
            resources[identity] = result
        resolved.append(result)
    first = next((line for line in lines.values() if line['errors']), None)
    if first:
        first['first_issue'] = True
    issues = sum(bool(line['errors']) for line in lines.values())
    return dict(lines=lines.values(), directory=directory, lists=[(code, choices[key].keys()) for key, code in lists.items()],
                issues=issues, resolved=resolved)


def save_works(user, obj, version, rows, *, replace=False):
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
        if replace:
            allocation.quantity = Decimal(0)
            allocation.item_quantities = {}
            allocation.selected_item_ids = []
            allocation.daily_override = None
        if None in values:
            if allocation.item_quantities:
                raise ValidationError(f'«{work.name}» уже содержит объёмы подработ за {month:%m.%Y}.')
            allocation.quantity = Decimal(values[None])
        else:
            if not replace and old and old.quantity and not old.item_quantities:
                raise ValidationError(f'«{work.name}» уже содержит общий объём за {month:%m.%Y}.')
            allocation.item_quantities = {**allocation.item_quantities, **values}
            allocation.selected_item_ids = sorted(map(int, allocation.item_quantities))
        if not replace and old and old.selected_item_ids and None in values:
            raise ValidationError(f'«{work.name}» содержит выбранные подработы за {month:%m.%Y}.')
        validate_plan_addition(work, allocation.selected_item_ids, user, old)
        allocation.save()
