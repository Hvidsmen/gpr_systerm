"""Ordered, permission-scoped links for external daily fact forms."""
from urllib.parse import urlencode

from django.urls import reverse


def external_steps(obj, day, allowed):
    # Reports stay on the works page and use its existing JS panel numbers.
    steps = {}
    base = reverse('production:fact_day_workspace')
    for key, label, section, panel in (
        ('works', 'Работы', 'works', 1),
        ('labor', 'Люди', 'labor', None),
        ('mechanization', 'Техника', 'mechanization', None),
        ('summary', 'Сводный отчёт', 'works', 5),
        ('period', 'План / факт СМГ', 'works', 6),
    ):
        if section not in allowed:
            continue
        query = dict(construction_object=obj.pk, date=day.isoformat(), section=section)
        if panel:
            query['entry_step'] = panel
        steps[key] = dict(label=label, panel=panel, url=base + '?' + urlencode(query))
    return steps
