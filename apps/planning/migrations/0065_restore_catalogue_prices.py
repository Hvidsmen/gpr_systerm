from datetime import date
from decimal import Decimal, InvalidOperation

from django.db import migrations


def positive(value):
    try:
        value = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return value if value.is_finite() and value > 0 else None


def snapshot_price(spec, today):
    fallback = positive(spec.get('unit_price'))
    current = None
    rows = sorted(spec.get('revenue_prices') or [], key=lambda row: (row.get('effective_from', ''), row.get('id', 0)))
    for row in rows:
        try:
            effective = date.fromisoformat(str(row.get('effective_from')))
        except (TypeError, ValueError):
            continue
        if effective > today:
            break
        current = positive(row.get('price'))
    return current or fallback


def specs(snapshot):
    return snapshot.get('works', []) if isinstance(snapshot, dict) else []


def restore_prices(apps, schema_editor):
    ProjectWork = apps.get_model('works', 'ProjectWork')
    WorkPrice = apps.get_model('works', 'WorkPrice')
    GlobalPlanVersion = apps.get_model('planning', 'GlobalPlanVersion')
    GlobalPlanReview = apps.get_model('planning', 'GlobalPlanReview')
    DailyScheduleEntry = apps.get_model('planning', 'DailyScheduleEntry')
    today = date.today()
    candidates = {}

    # Keep any still intact catalogue values as sources for their other
    # internal revisions.
    for work_id, value in ProjectWork.objects.exclude(unit_price=0).values_list('pk', 'unit_price'):
        amount = positive(value)
        if amount:
            candidates[work_id] = amount

    # Approved/frozen GPR snapshots and captured SMG rows survive catalogue
    # cache damage and preserve the prices that were actually used in plans.
    for model, field in ((GlobalPlanVersion, 'snapshot'), (GlobalPlanReview, 'snapshot')):
        for snapshot in model.objects.order_by('pk').values_list(field, flat=True).iterator(chunk_size=100):
            for spec in specs(snapshot):
                amount = snapshot_price(spec, today)
                try:
                    work_id = int(spec.get('id'))
                except (TypeError, ValueError):
                    continue
                if amount:
                    candidates[work_id] = amount
    for metadata in DailyScheduleEntry.objects.filter(kind='work').order_by('pk').values_list('metadata', flat=True).iterator(chunk_size=500):
        if not isinstance(metadata, dict):
            continue
        amount = snapshot_price(metadata, today)
        try:
            work_id = int(metadata.get('id'))
        except (TypeError, ValueError):
            continue
        if amount:
            candidates[work_id] = amount

    # Immutable price history is the final authority when it contains a
    # current non-zero value.  A later explicit zero is respected.
    histories = {}
    for row in WorkPrice.objects.filter(effective_from__lte=today).order_by('work_id', 'effective_from', 'pk').values('work_id', 'effective_from', 'price', 'reason'):
        histories.setdefault(row['work_id'], []).append(row)
    blocked = set()
    for work_id, rows in histories.items():
        amount = positive(rows[-1]['price'])
        if amount:
            candidates[work_id] = amount
        elif not (len(rows) == 1 and rows[0]['effective_from'] == date.min):
            blocked.add(work_id)

    # If a revision itself has no surviving price, use an exact sibling
    # revision only when every surviving source agrees on one value.
    works = list(ProjectWork.objects.values(
        'pk', 'company_id', 'section_id', 'complex_object_id', 'name', 'kind', 'unit', 'unit_price'))
    identities = {}
    for work in works:
        key = (work['company_id'], work['section_id'], work['complex_object_id'],
               ' '.join((work['name'] or '').split()).casefold(), work['kind'], work['unit'])
        identities.setdefault(key, []).append(work['pk'])
    for ids in identities.values():
        values = {candidates[work_id] for work_id in ids if work_id in candidates}
        if len(values) == 1:
            amount = values.pop()
            for work_id in ids:
                candidates.setdefault(work_id, amount)

    for work in ProjectWork.objects.filter(unit_price=0).iterator(chunk_size=500):
        amount = candidates.get(work.pk)
        if not amount or work.pk in blocked:
            continue
        rows = histories.get(work.pk, [])
        if not rows or not any(positive(row['price']) == amount for row in rows):
            WorkPrice.objects.create(
                company_id=work.company_id,
                work_id=work.pk,
                price=amount,
                effective_from=date.min,
                reason='Восстановление цены из сохранённого плана или редакции справочника',
            )
        ProjectWork.objects.filter(pk=work.pk).update(unit_price=amount)


class Migration(migrations.Migration):
    dependencies = [
        ('planning', '0064_taskemailnotice'),
        ('works', '0020_catalogue_archive'),
    ]
    operations = [migrations.RunPython(restore_prices, migrations.RunPython.noop)]
