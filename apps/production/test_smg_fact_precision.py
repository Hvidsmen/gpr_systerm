from decimal import Decimal
from uuid import uuid4

from django.test import TestCase

from apps.works.models import ProjectWorkItem
from . import test_dispatch as fixtures
from .models import DailyFact
from .test_planner_observer_fact import PlannerFactSetup


class SmgFactPrecisionTests(PlannerFactSetup, TestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.obj.parent = cls.other
        cls.obj.name = 'Бурводстрой'
        cls.obj.is_external = True
        cls.obj.save(update_fields=['parent', 'name', 'is_external'])

    def setUp(self):
        self.writer = self.login('PLANNER', 'OBSERVER')
        self.writer.access_groups.get(role__code='PLANNER').assigned_objects.clear()

    def set_plan(self, quantity, item=None):
        # Meeting-sheet imports preserve six places even for whole units.
        self.schedule.entries.filter(kind='work').update(rows=[{
            'date': self.day.isoformat(), 'item_id': item.pk if item else None, 'quantity': quantity,
        }])

    def autosave(self, actual, *, item=None, existing=None):
        scope = dict(self.params(), session=str(uuid4()), actor_id=self.writer.pk, company_id=self.company.pk)
        self.assertEqual(self.post_json('production_live', **scope).status_code, 200)
        key = f'item:{self.work.pk}:{item.pk}' if item else f'work:{self.work.pk}'
        claim = self.post_json('work_claims', **scope, key=key, action='take')
        self.assertEqual(claim.status_code, 200, claim.content)
        row = {'kind': 'works', 'prefix': 'works-0', 'values': {
            'project_work': self.work.pk, 'work_claim_token': scope['session'], 'actual_quantity': actual,
        }}
        if item:
            row['values']['work_item'] = item.pk
        if existing:
            row.update(id=existing.pk, version=existing.updated_at.isoformat())
        return self.post_json('production_batch_save', **scope, rows=[row], batch_id=str(uuid4()))

    def assert_saved(self, plan, actual):
        fact = DailyFact.objects.get(project_work=self.work, date=self.day, reported_by=self.writer)
        self.assertFalse(fact.outside_smg)
        self.assertEqual(fact.actual_quantity, Decimal(actual))
        self.assertEqual(fact.smg_plan_quantity, Decimal(plan))
        self.assertEqual(self.schedule.entries.get(kind='work').rows[0]['quantity'], plan)
        return fact

    def test_integer_fact_with_excel_plan_trailing_zeros(self):
        self.set_plan('1.000000')
        response = self.autosave('1')
        self.assertEqual(response.status_code, 200, response.content)
        self.assert_saved('1.000000', '1')

    def test_editing_component_keeps_all_six_plan_digits(self):
        self.work.kind = 'COMPOSITE'
        self.work.save(update_fields=['kind'])
        item = ProjectWorkItem.objects.create(
            company=self.company, project_work=self.work, name='Монтаж ТСГ', unit='шт',
            weight=100, quantity_per_unit=2,
        )
        self.set_plan('1.333333', item)
        previous = DailyFact.objects.create(
            company=self.company, date=self.day, project_work=self.work, work_item=item,
            actual_quantity=2, reported_by=self.writer,
        )
        response = self.autosave('1.123', item=item, existing=previous)
        self.assertEqual(response.status_code, 200, response.content)
        saved = self.assert_saved('1.333333', '1.123')
        self.assertEqual(saved.pk, previous.pk)
        self.assertEqual(saved.work_item_id, item.pk)

    def test_autosave_rounds_down_to_whole_units(self):
        self.set_plan('1.000000')
        response = self.autosave('19.0001')
        self.assertEqual(response.status_code, 200, response.content)
        self.assert_saved('1.000000', '19')

    def test_autosave_rounds_comma_tie_up(self):
        self.set_plan('1.333333')
        response = self.autosave('1,2345')
        self.assertEqual(response.status_code, 200, response.content)
        self.assert_saved('1.333333', '1.235')

    def assert_confirmed_quantity(self, raw, expected):
        self.set_plan('1.333333')
        data = fixtures.DispatcherTests.payload(self, 'writer', 'works')
        data.update({'works-0-actual_quantity': raw, 'action': 'confirm'})
        response = self.client.post(self.url, data)
        self.assertEqual(response.status_code, 302)
        self.assert_saved('1.333333', expected)

    def test_day_form_rounds_half_a_thousandth_up(self):
        self.assert_confirmed_quantity('0.0005', '0.001')

    def test_day_form_rounds_comma_input_and_preserves_fractional_plan(self):
        self.assert_confirmed_quantity('19,0001', '19')

    def assert_invalid_actual(self, raw):
        self.set_plan('1.333333')
        response = self.autosave(raw)
        self.assertEqual(response.status_code, 400)
        self.assertIn('actual_quantity', response.json()['errors'][0]['fields'])
        self.assertFalse(DailyFact.objects.exists())

    def test_rejects_negative_before_rounding_to_zero(self):
        self.assert_invalid_actual('-0.0001')

    def test_rejects_carry_beyond_nine_integer_digits(self):
        self.assert_invalid_actual('999999999,9995')
