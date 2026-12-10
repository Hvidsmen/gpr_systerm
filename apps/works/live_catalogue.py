"""Apply current work metadata to historical planning snapshots.

Plan and fact rows keep their identities and quantities.  Catalogue fields are
live, while prices are rebuilt from their effective-dated history.
"""
CATALOGUE_FIELDS = (
    'name', 'unit', 'unit_price', 'kind', 'allow_fractional', 'items',
    'complex_object_id', 'complex_object_name',
)


def overlay_snapshot(snapshot, company, *, start=None, end=None):
    from .models import ProjectWork
    from .prices import freeze_prices, reprice_plan_rows
    from .progress import work_specification

    specs = snapshot.get('works', [])
    ids = [spec.get('id') for spec in specs if spec.get('id')]
    works = {
        work.pk: work
        for work in ProjectWork.objects.filter(company=company, pk__in=ids)
        .select_related('section', 'complex_object', 'load_profile')
        .prefetch_related('items__load_profile__items', 'load_profile__items')
    }
    for captured in specs:
        work = works.get(captured.get('id'))
        if not work:
            continue
        live = work_specification(work)
        for field in CATALOGUE_FIELDS:
            if field in live:
                captured[field] = live[field]
        if 'valuation_items' in captured:
            by_id = {item['id']: item for item in live.get('items', [])}
            captured['valuation_items'] = [
                by_id[item.get('id')] for item in captured['valuation_items']
                if item.get('id') in by_id
            ]

    freeze_prices(snapshot, company, in_place=True)
    for spec in specs:
        reprice_plan_rows(spec, spec.get('plans', []), start=start, end=end)
    return snapshot
