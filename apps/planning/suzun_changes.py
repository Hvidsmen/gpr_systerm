"""Reconcile editable monthly allocations before a Suzun import."""
from collections import defaultdict
from decimal import Decimal
from hashlib import sha256
import json

from django.core.exceptions import ValidationError
from django.core.signing import Signer
from django.utils.crypto import constant_time_compare

from .bulk_add import editable_months


def reconcile(version, dates, rows, planner, replace, nonce, *, confirm=None):
    """Use the same keys as save_works and apply_gpr. Only prune on confirmed apply."""
    months = sorted(dates.values())
    works = version.work_allocations.filter(month__in=months)
    resources = version.resource_allocations.filter(month__in=months, kind__in=['labor', 'equipment'])
    if planner:
        resources = resources.none()
    if confirm is not None:
        if version.status not in ('DRAFT', 'REJECTED') or not set(months) <= set(editable_months(version)):
            raise ValidationError('Замена доступна только для редактируемых месяцев черновика или версии на доработке.')
        works = works.select_for_update()
        resources = resources.select_for_update()

    current = defaultdict(dict)
    incoming = defaultdict(dict)
    work_keys = set()
    volumes = defaultdict(lambda: defaultdict(Decimal))
    for row in rows:
        day = dates[f"month_{row['column']}"]
        if row['kind'] == 'work':
            work_keys.add((day, row['parent_id']))
            volumes[day][row['target_unit_label'] or 'без ед.'] += Decimal(row['quantity'])
            key = ('work', row['parent_id'], row['target_id'] if row['target_type'] == 'item' else None)
        elif planner:
            continue
        else:
            key = (row['kind'], row['target_id'], '')
        incoming[day][key] = Decimal(row['quantity'])

    stale_works, stale_resources, revisions = [], [], []
    for work in works.order_by('pk'):
        revisions.append(('w', work.pk, work.updated_at))
        values = work.item_quantities or {None: work.quantity}
        for item, amount in values.items():
            current[work.month]['work', work.work_id, int(item) if item else None] = Decimal(str(amount))
        if (work.month, work.work_id) not in work_keys:
            stale_works.append(work.pk)
    for resource in resources.order_by('pk'):
        revisions.append(('r', resource.pk, resource.updated_at))
        key = (resource.kind, resource.brigade_id or resource.equipment_type_id, resource.equipment_number or '')
        current[resource.month][key] = resource.count
        if key not in incoming[resource.month]:
            stale_resources.append(resource.pk)

    def totals(values):
        return {
            'work': sum(k[0] == 'work' for k in values),
            'equipment': sum(v for k, v in values.items() if k[0] == 'equipment'),
            'labor': sum(v for k, v in values.items() if k[0] == 'labor'),
        }

    summary = []
    for month in months:
        before, new = current[month], incoming[month]
        summary.append(dict(month=month, before=totals(before), after=totals(new if replace else before | new),
                            volumes=dict(volumes[month]), removed=len(before.keys() - new.keys()) if replace else 0))

    if not replace and confirm is None:
        return summary, None

    # Bind approval to the reviewed mappings, values, month selection and saved plan.
    state = [version.pk, nonce, planner, dates, rows, revisions]
    digest = sha256(json.dumps(state, default=str, sort_keys=True).encode()).hexdigest()
    signature = Signer(salt='planning.suzun.replace').signature(digest)
    if confirm is not None:
        if not replace or not constant_time_compare(signature, confirm):
            raise ValidationError('Сверьте итоги замены и подтвердите их. При изменении данных нужна повторная сверка.')
        version.work_allocations.filter(pk__in=stale_works).delete()
        version.resource_allocations.filter(pk__in=stale_resources).delete()
    return summary, signature
