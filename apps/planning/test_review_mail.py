from django.test import SimpleTestCase
from .review_mail import changes


class ReviewMailTests(SimpleTestCase):
    def test_monthly_volumes_and_daily_levels(self):
        def snapshot(n):
            days = ['2026-12-01', '2026-12-02', '2026-12-04']
            return dict(works=[dict(id=1, name='Сети', complex_object_name='УЗА 33',
                                    items=[dict(id=2, name='Кабель', unit='м')],
                                    plans=[dict(date=d, item_id=2, quantity=n) for d in days])],
                        resources=dict(
                            labor=[dict(date=d, brigade_id=5, label='Мастер', planned_workers=n) for d in days],
                            equipment=[dict(date=d, equipment_type_id=7, equipment_number='А',
                                            label='Кран', planned_count=n) for d in days],
                            fuel=[dict(date=d, fuel_type='DT', label='ДТ', planned_liters=n, planned_balance=n)
                                  for d in days]))
        old, new = snapshot(1), snapshot(2)
        self.assertEqual(changes(old, old), [])
        result = dict(changes(old, new))
        work, = result['Работы']
        self.assertEqual((work['name'], work['before'], work['after']), ('УЗА 33 / Сети / Кабель', '3', '6'))
        for section in ['Персонал', 'Техника']:
            self.assertEqual([(r['period'], r['after']) for r in result[section]],
                             [('01–02.12.2026', '2'), ('04.12.2026', '2')])
        self.assertEqual(sorted(r['after'] for r in result['ГСМ']), ['2', '2', '6'])
        self.assertEqual(dict(changes(old, {}))['Работы'][0]['after'], '0')
        self.assertEqual(dict(changes({}, new))['Работы'][0]['before'], '0')
