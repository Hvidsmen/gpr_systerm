"""Version 1 of the compact GPR snapshot, also used to seed migration 0073."""
from calendar import monthrange
from decimal import Decimal
from hashlib import sha256
import json


def number(value):
    return format(Decimal(str(value or 0)).normalize(), 'f').replace('.', ',')


def snapshot_v1(version, item_model):
    # Match the estimator's period and the zero-volume rule in estimate_review.work_ids.
    if version.planning_month:
        start = version.planning_month
        end = start.replace(day=monthrange(start.year, start.month)[1])
    else:
        start = (version.workspace.continuation_start if version.workspace_id else None) or version.start_date
        end = version.end_date
    rows = version.work_allocations.filter(
        company_id=version.company_id, work__company_id=version.company_id, month__range=(start, end),
    ).order_by('month').values(
        'work_id', 'work__complex_object__name', 'work__section__name', 'work__name', 'work__unit',
        'month', 'quantity', 'item_quantities', 'selected_item_ids', 'load_profile_id', 'daily_override',
    )
    result = {}
    item_ids = set()
    for row in rows:
        if not row['quantity'] and not row['item_quantities']:
            continue
        key = str(row['work_id'])
        if key not in result:
            path = [row['work__section__name'], row['work__complex_object__name'], row['work__name']]
            result[key] = {'name': ' / '.join(filter(None, path)), 'months': {}}
        selected = set(map(str, row['selected_item_ids'] or []))
        volumes = row['item_quantities'] or {}
        ids = selected | set(volumes)
        item_ids.update(int(i) for i in ids if i.isdecimal())
        result[key]['months'][row['month'].strftime('%Y-%m')] = {
            'volume': f"{number(row['quantity'])} {row['work__unit']}",
            'items': {i: number(volumes[i]) if i in volumes else 'в составе' for i in ids},
            'selected': sorted(selected), 'profile': row['load_profile_id'],
            'daily': sha256(json.dumps(row['daily_override'], sort_keys=True).encode()).hexdigest()
                     if row['daily_override'] else '',
        }
    if item_ids:
        labels = {str(pk): (name, unit) for pk, name, unit in item_model.objects.using(version._state.db).filter(
            company_id=version.company_id, pk__in=item_ids).values_list('pk', 'name', 'unit')}
        for work in result.values():
            for month in work['months'].values():
                for pk, value in month['items'].items():
                    name, unit = labels.get(pk, ('Подработа', ''))
                    month['items'][pk] = f'{name} №{pk} · {value}' + (f' {unit}' if value != 'в составе' else '')
    return result
